# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. https://mozilla.org/MPL/2.0/

"""Run the shared action entry points against real Git histories and offline GitHub fixtures."""

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "maintenance"))
import plan
import publish

REPO = "featuremine/titan"
VERSION = "1.0.4"
WIN = "titan-{version}-Windows-AMD64.exe"
LINUX = "titan-{version}-Linux-x86_64.AppImage"


class MaintenanceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        plan.git("init", "-q")
        plan.git("config", "user.name", "CI")
        plan.git("config", "user.email", "ci@example.org")
        Path("VERSION").write_text(VERSION + "\n")
        Path("app.cpp").write_text("unchanged")
        self.base = self.commit()
        plan.git("tag", "v" + VERSION)
        Path("docs").mkdir()
        Path("docs/windows.md").write_text("CI guide")
        Path(".github/workflows").mkdir(parents=True)
        Path(".github/workflows/cmake-pr.yml").write_text("name: CI")
        self.head = self.commit()
        self.pr = {
            "number": 19, "merged": False, "labels": [],
            "base": {"ref": "main", "sha": self.base},
            "head": {"ref": "dev", "sha": self.head, "repo": {"full_name": REPO}},
        }
        self.event = {"action": "opened", "pull_request": self.pr}
        self.labels("maintenance", "maintenance:windows", "maintenance:publish")
        self.release = {"id": 14, "tag_name": "v1.0.4", "draft": False, "assets": []}
        self.run_info = {"id": 12, "event": "pull_request", "head_sha": self.head,
                         "head_branch": "dev", "head_repository": {"full_name": REPO},
                         "conclusion": "success", "pull_requests": []}
        env = patch.dict(os.environ, GITHUB_REPOSITORY=REPO, GITHUB_EVENT_NAME="pull_request",
                         GITHUB_EVENT_PATH="event.json", GITHUB_SHA=self.head,
                         GITHUB_OUTPUT="outputs", MAINTENANCE_PLATFORMS="linux,windows,macos",
                         MAINTENANCE_PATHS="", MAINTENANCE_WORKFLOW="cmake-pr.yml",
                         MAINTENANCE_ASSETS=json.dumps({"windows": [WIN], "linux": [LINUX]}))
        env.start()
        self.addCleanup(env.stop)
        api = patch.object(plan, "api", return_value=self.release)
        self.api = api.start()
        self.addCleanup(api.stop)

    def commit(self):
        plan.git("add", "-A")
        plan.git("commit", "-qm", "test")
        return plan.git("rev-parse", "HEAD")

    def labels(self, *names):
        self.pr["labels"] = [{"name": name} for name in names]

    def test_windows_only_and_stable_merge_identity(self):
        result = plan.make_plan(self.event)
        self.assertEqual(result.outputs(), {
            "mode": "maintenance", "source-sha": self.base, "release-tag": "v1.0.4",
            "artifact-prefix": result.prefix, "publish-missing": "true",
            "build-windows": "true", "build-linux": "false", "build-macos": "false",
        })
        self.event["action"] = "closed"
        self.assertIsNone(plan.make_plan(self.event, closing=True))
        self.pr["merged"] = True
        self.assertEqual(plan.make_plan(self.event, closing=True), result)

    def test_selection_without_publication(self):
        for labels, platforms in [
            ([], ()), (["linux", "macos"], ("linux", "macos")),
            (["all"], ("linux", "macos", "windows")),
        ]:
            self.labels("maintenance", "unrelated", *("maintenance:" + p for p in labels))
            result = plan.make_plan(self.event)
            self.assertEqual(result.selected, platforms)
            self.assertFalse(result.publish)
        os.environ["MAINTENANCE_PLATFORMS"] = "windows,linux"
        self.assertEqual(plan.make_plan(self.event).selected, ("linux", "windows"))

    def test_labels_cannot_repurpose_existing_artifacts(self):
        original = plan.make_plan(self.event)
        self.labels("maintenance", "maintenance:windows")
        test_only = plan.make_plan(self.event)
        self.assertNotEqual(test_only.prefix, original.prefix)
        self.labels("maintenance", "maintenance:all", "maintenance:publish")
        self.assertNotEqual(plan.make_plan(self.event).prefix, original.prefix)
        self.labels("maintenance", "maintenance:windows", "maintenance:publish")
        self.pr["number"] += 1
        self.assertNotEqual(plan.make_plan(self.event).prefix, original.prefix)

    def test_unlabelled_pr_uses_legacy_path(self):
        self.labels("feature")
        self.assertIsNone(plan.make_plan(self.event))
        self.api.assert_not_called()

    def test_invalid_requests(self):
        os.environ["MAINTENANCE_PLATFORMS"] = "windows"
        for labels in [("maintenance:windows",), ("maintenance", "maintenance:linux"),
                       ("maintenance", "maintenance:publish"), ("maintenance", "maintenance:typo")]:
            self.labels(*labels)
            with self.subTest(labels=labels), self.assertRaises(ValueError):
                plan.make_plan(self.event)

    def test_wrong_branches_fork_and_event(self):
        for target, key, value in [
            (self.pr["head"], "ref", "other"), (self.pr["base"], "ref", "dev"),
            (self.pr["head"]["repo"], "full_name", "fork/titan"),
            (os.environ, "GITHUB_EVENT_NAME", "pull_request_target"),
        ]:
            with patch.dict(target, {key: value}), self.assertRaises(ValueError):
                plan.make_plan(self.event)

    def test_changed_version_product_packaging_and_renames(self):
        for name in ("VERSION", "app.cpp", "CMakeLists.txt", "scripts/package.cmake",
                     ".gitmodules", "docs/config.json", ".github/scripts/build.py", "tests/test.py"):
            plan.git("restore", "--source", self.head, "--staged", "--worktree", ".")
            path = Path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("modified")
            self.pr["head"]["sha"] = self.commit()
            with self.subTest(name=name), self.assertRaises(ValueError):
                plan.make_plan(self.event)
        plan.git("restore", "--source", self.head, "--staged", "--worktree", ".")
        Path("app.cpp").rename("README.md")
        with self.assertRaisesRegex(ValueError, "app.cpp"):
            plan.validate_tree(self.base, self.commit(), set())

    def test_merge_resolution_and_base_drift(self):
        Path("app.cpp").write_text("merge conflict resolution")
        modified = self.commit()
        with patch.dict(os.environ, GITHUB_SHA=modified), self.assertRaisesRegex(ValueError, "app.cpp"):
            plan.make_plan(self.event)
        self.pr["base"]["sha"] = modified
        with self.assertRaisesRegex(ValueError, "app.cpp"):
            plan.make_plan(self.event)

    def test_symlink_and_gitlink_rejected(self):
        for mode, obj in [("120000", plan.git("rev-parse", "HEAD:app.cpp")), ("160000", self.head)]:
            plan.git("update-index", "--add", "--cacheinfo", f"{mode},{obj},README.md")
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                plan.validate_tree(self.base, plan.git("write-tree"), set())

    def test_narrowing_cannot_expand_allowlist(self):
        os.environ["MAINTENANCE_PATHS"] = "docs/windows.md\n.github/workflows/cmake-pr.yml"
        plan.make_plan(self.event)
        for paths in ["docs/windows.md", "app.cpp", "docs/**"]:
            with patch.dict(os.environ, MAINTENANCE_PATHS=paths), self.assertRaises(ValueError):
                plan.make_plan(self.event)

    def test_release_must_exist_and_be_writable_for_publication(self):
        for extra in [{"draft": True}, {"tag_name": "v2.0.0"}, {"immutable": True}]:
            self.api.return_value = {**self.release, **extra}
            with self.assertRaises(ValueError):
                plan.make_plan(self.event)
        self.labels("maintenance")
        self.assertFalse(plan.make_plan(self.event).publish)

    def test_only_current_successful_workflow_may_supply_assets(self):
        for field, bad_value in [
            ("conclusion", "failure"), ("conclusion", None), ("head_sha", self.base),
            ("event", "push"), ("head_branch", "other"), ("head_repository", {"full_name": "fork"}),
        ]:
            run = {**self.run_info, field: bad_value}
            with patch.object(publish, "api", return_value={"workflow_runs": [run]}), \
                    self.assertRaises(ValueError):
                publish.build_run(self.pr)
        runs = [{**self.run_info, "conclusion": "failure"}, self.run_info]
        with patch.object(publish, "api", return_value={"workflow_runs": runs}), \
                self.assertRaises(ValueError):
            publish.build_run(self.pr)

    def test_expected_assets_are_exact_and_versioned(self):
        result = plan.make_plan(self.event)
        for patterns in [[], ["other.exe"], ["../x-{version}"], ["*-{version}.exe"],
                         [WIN, WIN], ["-f{version}"], ["bad#{version}"]]:
            os.environ["MAINTENANCE_ASSETS"] = json.dumps({"windows": patterns})
            with self.subTest(patterns=patterns), self.assertRaises(ValueError):
                publish.expected_files(result)

    def simulate_publication(self, artifacts, existing=()):
        result = plan.make_plan(self.event)
        self.uploads = []

        def fake_api(endpoint):
            if endpoint.startswith("actions/"):
                self.assertIn("cmake-pr.yml/runs?event=pull_request&branch=dev&head_sha=" + self.head, endpoint)
                return {"workflow_runs": [self.run_info]}
            return {**self.release, "assets": [{"name": n} for n in existing]}

        def fake_gh(args, check):
            self.assertTrue(check)
            if args[1] == "run":
                self.assertEqual(args[:5], ["gh", "run", "download", "12", "--dir"])
                platform = args[-1].split("-")[-1]
                self.assertEqual(args[-1], f"{result.prefix}-{platform}")
                directory = Path(args[5])
                directory.mkdir()
                for name, content in artifacts[platform].items():
                    (directory / name).write_bytes(content)
            else:
                self.assertEqual(args[:4], ["gh", "release", "upload", "v1.0.4"])
                self.assertNotIn("--clobber", args)
                self.uploads.extend(Path(p).name for p in args[4:])

        with patch.object(publish, "api", side_effect=fake_api), \
                patch.object(subprocess, "run", side_effect=fake_gh):
            publish.publish(self.pr, result)

    def test_publish_missing_and_repeat(self):
        self.labels("maintenance", "maintenance:linux", "maintenance:windows", "maintenance:publish")
        win, linux = (s.format(version=VERSION) for s in (WIN, LINUX))
        artifacts = {"windows": {win: b"installer"}, "linux": {linux: b"app"}}
        self.simulate_publication(artifacts, [linux])
        self.assertEqual(self.uploads, [win])
        self.simulate_publication(artifacts, [linux, win])
        self.assertEqual(self.uploads, [])

    def test_validate_all_platforms_before_upload(self):
        self.labels("maintenance", "maintenance:linux", "maintenance:windows", "maintenance:publish")
        win = WIN.format(version=VERSION)
        for files in [{}, {"wrong": b"x"}, {win: b""}, {win: b"x", "extra": b"x"}]:
            with self.subTest(files=files), self.assertRaises(ValueError):
                self.simulate_publication({"windows": files, "linux": {LINUX.format(version=VERSION): b"x"}})
            self.assertEqual(self.uploads, [])

    def test_removed_labels_never_publish_same_version_draft(self):
        self.labels()
        self.event["action"] = "closed"
        self.pr["merged"] = True
        Path("event.json").write_text(json.dumps(self.event))
        with patch.object(publish, "publish") as upload:
            publish.main()
            upload.assert_not_called()
        self.assertEqual(Path("outputs").read_text(), "mode=maintenance\n")

    def run_legacy(self, script, *, base="main", head="dev"):
        repo = Mock()
        github = Mock()
        github.Github.return_value.get_repo.return_value = repo
        repo.get_releases.return_value = [Mock(tag_name="v1.0.4", draft=False)]
        plan.git("update-ref", f"refs/remotes/origin/{base}", self.base)
        with patch.dict(sys.modules, github=github), patch.dict(
                os.environ, GIT_MERGE_BASE=base, GIT_MERGE_HEAD=head, GIT_MERGE_COMMIT=self.head):
            runpy.run_path(str(ROOT / script), run_name="__main__")
        return repo

    def test_regular_pr_does_not_create_draft(self):
        repo = self.run_legacy("utility/versioncheck", base="dev", head="feature")
        repo.create_git_release.assert_not_called()
        self.assertEqual(Path("outputs").read_text(), "release=regular\n")

    def test_legacy_main_still_requires_version_bump(self):
        with self.assertRaisesRegex(RuntimeError, "proper version bump"):
            self.run_legacy("utility/versioncheck")

    def test_regular_release_still_creates_draft(self):
        self.labels()
        Path("VERSION").write_text("1.0.5\n")
        self.pr["head"]["sha"] = self.commit()
        os.environ["GITHUB_SHA"] = self.pr["head"]["sha"]
        self.assertIsNone(plan.make_plan(self.event))
        repo = self.run_legacy("utility/versioncheck")
        repo.create_git_release.assert_called_once()
        self.assertEqual(repo.create_git_release.call_args.args[0], "v1.0.5")
        self.assertTrue(repo.create_git_release.call_args.kwargs["draft"])
        self.assertEqual(Path("outputs").read_text(), "release=release\n")
        Path("outputs").write_text("")
        self.event["action"] = "closed"
        self.pr["merged"] = True
        Path("event.json").write_text(json.dumps(self.event))
        publish.main()
        self.assertEqual(Path("outputs").read_text(), "")

    def test_utility_and_release_entrypoints(self):
        # Run the actual composite shell commands with only the GitHub CLI replaced.
        fixture = Path("fixture-bin")
        fixture.mkdir()
        gh = fixture / "gh"
        gh.write_text("""#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
if args[0] == "api" and "/releases/tags/" in args[1]:
    print(os.environ["FAKE_RELEASE"])
elif args[0] == "api" and "/actions/workflows/" in args[1]:
    print(os.environ["FAKE_RUNS"])
elif args[:3] == ["run", "download", "12"]:
    assert args[-1] == os.environ["EXPECTED_ARTIFACT"]
    directory = pathlib.Path(args[4])
    directory.mkdir()
    (directory / "titan-1.0.4-Windows-AMD64.exe").write_bytes(b"MZfixture")
elif args[:3] == ["release", "upload", "v1.0.4"]:
    assert len(args) == 4
    pathlib.Path("uploaded").write_text(pathlib.Path(args[3]).name)
else:
    raise RuntimeError(args)
""")
        gh.chmod(0o755)
        os.environ.update(PATH=str(fixture.resolve()) + os.pathsep + os.environ["PATH"],
                          FAKE_RELEASE=json.dumps(self.release),
                          FAKE_RUNS=json.dumps({"workflow_runs": [self.run_info]}))

        def invoke(action):
            path = ROOT / action
            meta = yaml.safe_load((path / "action.yml").read_text())
            self.assertEqual(meta["inputs"]["maintenance"]["default"], "false")
            step = next(s for s in meta["runs"]["steps"] if s.get("id") == "maintenance")
            self.assertIn("inputs.maintenance == 'true'", step["if"])
            Path("event.json").write_text(json.dumps(self.event))
            Path("outputs").write_text("")
            os.environ["GITHUB_ACTION_PATH"] = str(path)
            subprocess.run(["bash", "-e", "-c", step["run"]], check=True)
            return dict(line.split("=", 1) for line in Path("outputs").read_text().splitlines())

        result = invoke("utility")
        self.assertEqual(result, plan.make_plan(self.event).outputs())
        self.assertFalse(Path("uploaded").exists())
        os.environ["EXPECTED_ARTIFACT"] = result["artifact-prefix"] + "-windows"
        self.event["action"] = "closed"
        self.pr["merged"] = True
        self.assertEqual(invoke("release"), {"mode": "maintenance"})
        self.assertEqual(Path("uploaded").read_text(), WIN.format(version=VERSION))

    def test_package_build_checks_checkout_and_upload_flag(self):
        meta = yaml.safe_load((ROOT / "package/build/action.yml").read_text())
        self.assertEqual(meta["inputs"]["maintenance_source"]["default"], "")
        guard = meta["runs"]["steps"][0]
        self.assertEqual(guard["if"], "inputs.maintenance_source != ''")
        for sha, upload, code in [(self.head, "false", 0), (self.base, "false", 1),
                                  (self.head, "true", 1)]:
            result = subprocess.run(["bash", "-e", "-c", guard["run"]], capture_output=True,
                                    env=dict(os.environ, UPLOAD=upload, EXPECTED_SOURCE=sha))
            self.assertEqual(result.returncode, code)
