# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. https://mozilla.org/MPL/2.0/

"""Publish only missing, explicitly named assets from the reviewed PR build."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from plan import api, event_data, git, make_plan


def build_run(pr):
    workflow = os.environ["MAINTENANCE_WORKFLOW"]
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+\.ya?ml", workflow):
        raise ValueError("Expected a workflow filename")
    head = pr["head"]["sha"]
    runs = api(f"actions/workflows/{workflow}/runs?event=pull_request&branch=dev&head_sha={head}")
    # GitHub can clear pull_requests after a merge. The artifact name also
    # binds the PR number. Never fall back to an older successful run.
    for run in sorted(runs["workflow_runs"], key=lambda r: r["id"], reverse=True):
        if (run["head_sha"] == head and run["event"] == "pull_request"
                and run["head_branch"] == "dev"
                and (run["head_repository"] or {}).get("full_name") == os.environ["GITHUB_REPOSITORY"]):
            if run["conclusion"] == "success":
                return run["id"]
            break
    raise ValueError(f"No successful current run for PR #{pr['number']} at {head}")


def expected_files(plan):
    config = json.loads(os.environ["MAINTENANCE_ASSETS"])
    files = {}
    seen = set()
    for platform in plan.selected:
        templates = config.get(platform)
        if not isinstance(templates, list) or not templates:
            raise ValueError(f"Expected an asset list for {platform}")
        files[platform] = set()
        for template in templates:
            name = template.replace("{version}", plan.version)
            if "{version}" not in template or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", name):
                raise ValueError(f"Expected a versioned asset basename, got {template!r}")
            if name.lower() in seen:
                raise ValueError(f"Duplicate asset {name}")
            seen.add(name.lower())
            files[platform].add(name)
    return files


def publish(pr, plan):
    tag = f"v{plan.version}"
    expected = expected_files(plan)
    run = build_run(pr)
    with tempfile.TemporaryDirectory() as tmp:
        # Validate every requested artifact before making any release changes.
        files = []
        for platform, names in expected.items():
            directory = Path(tmp) / platform
            subprocess.run(["gh", "run", "download", str(run), "--dir", str(directory),
                            "--name", f"{plan.prefix}-{platform}"], check=True)
            entries = list(directory.iterdir())
            if {p.name for p in entries} != names:
                raise ValueError(f"Unexpected {platform} artifact contents, expected {sorted(names)}")
            for entry in entries:
                if entry.is_symlink() or not entry.is_file() or not entry.stat().st_size:
                    raise ValueError(f"Invalid release file {entry.name}")
            files.extend(entries)

        release = api(f"releases/tags/{tag}")
        if (release["id"] != plan.release_id or release["draft"] or release.get("immutable")
                or release["tag_name"] != tag):
            raise ValueError(f"Release {tag} changed during maintenance")
        existing = {a["name"].lower() for a in release["assets"]}
        missing = [str(p) for p in files if p.name.lower() not in existing]
        if missing:
            # No --clobber, including when another upload races this one.
            subprocess.run(["gh", "release", "upload", tag, *missing], check=True)
        else:
            print(f"All requested assets already exist on {tag}")


def main():
    event = event_data()
    pr = event["pull_request"]
    plan = make_plan(event, closing=True)
    if not plan:
        # Removing the labels before merge must not publish a same-version draft.
        if not pr["merged"] or pr["base"]["ref"] != "main":
            return
        merge = os.environ["GITHUB_SHA"]
        if git("diff", "--name-only", f"{merge}^1", merge, "--", "VERSION"):
            return  # The normal draft publication path handles version bumps.
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print("mode=maintenance", file=output)
    if plan and plan.publish:
        publish(pr, plan)


if __name__ == "__main__":
    main()
