# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. https://mozilla.org/MPL/2.0/

"""Shared, read-only checks for maintenance builds and their merged PRs."""

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess

PLATFORMS = {"linux", "macos", "windows"}


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def api(path):
    repo = os.environ["GITHUB_REPOSITORY"]
    return json.loads(subprocess.check_output(["gh", "api", f"repos/{repo}/{path}"]))


def allowed(path):
    return bool(re.fullmatch(r"README\.md|docs/(?:[^/\r\n]+/)*[^/\r\n]+\.md"
                             r"|\.github/workflows/[^/\r\n]+\.ya?ml", path))


def validate_tree(source, revision, paths):
    # Check raw modes too: a symlink or gitlink is not a documentation file.
    raw = subprocess.check_output([
        "git", "diff", "--raw", "-z", "--no-renames", "--ignore-submodules=none",
        source, revision, "--",
    ])
    entries = iter(raw.split(b"\0")[:-1])
    for header in entries:
        path = os.fsdecode(next(entries))
        modes = header[1:].split()[:2]
        if (not allowed(path) or (paths and path not in paths)
                or any(mode not in (b"000000", b"100644") for mode in modes)):
            raise ValueError(f"Maintenance cannot change {path!r}. Use a versioned release.")


def platforms(value):
    selected = {p.strip() for p in value.split(",")}
    if not selected <= PLATFORMS:
        raise ValueError(f"Invalid maintenance_platforms: {value!r}")
    return selected


@dataclass(frozen=True)
class Plan:
    version: str
    source: str
    selected: tuple
    publish: bool
    prefix: str
    release_id: int

    def outputs(self):
        return {
            "mode": "maintenance",
            "release-tag": f"v{self.version}",
            "source-sha": self.source,
            "artifact-prefix": self.prefix,
            "publish-missing": str(self.publish).lower(),
            **{f"build-{p}": str(p in self.selected).lower() for p in sorted(PLATFORMS)},
        }


def make_plan(event, *, closing=False):
    pr = event["pull_request"]
    if closing and not pr["merged"]:
        return None
    labels = {label["name"].lower() for label in pr["labels"]}
    labels = {s for s in labels if s == "maintenance" or s.startswith("maintenance:")}
    if not labels:
        return None
    if "maintenance" not in labels:
        raise ValueError("Platform and publish labels require the maintenance label")
    if (os.environ["GITHUB_EVENT_NAME"] != "pull_request"
            or (event["action"] == "closed") != closing
            or pr["base"]["ref"] != "main" or pr["head"]["ref"] != "dev"
            or pr["head"]["repo"]["full_name"] != os.environ["GITHUB_REPOSITORY"]):
        raise ValueError("Maintenance requires a same-repository dev -> main PR")

    supported = platforms(os.environ["MAINTENANCE_PLATFORMS"])
    requested = {s.split(":", 1)[1] for s in labels if ":" in s}
    publish = "publish" in requested
    requested.discard("publish")
    if requested - supported - {"all"}:
        raise ValueError(f"Unsupported maintenance labels: {sorted(labels)}")
    selected = sorted(supported if "all" in requested else requested)
    if publish and not selected:
        raise ValueError("maintenance:publish requires a platform")

    paths = set(os.environ.get("MAINTENANCE_PATHS", "").splitlines()) - {""}
    if not all(allowed(path) for path in paths):
        raise ValueError("maintenance_paths can only narrow the CI and Markdown allowlist")
    merge = os.environ["GITHUB_SHA"]
    head = pr["head"]["sha"]
    base = f"{merge}^1" if closing else pr["base"]["sha"]
    version = git("show", f"{base}:VERSION")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Expected a published three-part version")
    tag = f"v{version}"
    source = git("rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
    # Compare all three trees to the tag, including any merge resolutions.
    for revision in (base, head, merge):
        validate_tree(source, revision, paths)
    release = api(f"releases/tags/{tag}")
    if release["tag_name"] != tag or release["draft"]:
        raise ValueError(f"Expected published release {tag}")
    if publish and release.get("immutable"):
        raise ValueError(f"Cannot add assets to immutable release {tag}")

    # Recompute this identifier on merge. Label changes must never turn a
    # test-only artifact into an uploadable one, even at the same head SHA.
    identity = [os.environ["GITHUB_REPOSITORY"], pr["number"], head, tag, source,
                release["id"], sorted(labels), selected]
    fingerprint = sha256(json.dumps(identity).encode()).hexdigest()
    prefix = f"maintenance-{pr['number']}-{fingerprint}"
    return Plan(version, source, tuple(selected), publish, prefix, release["id"])


def event_data():
    return json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())


if __name__ == "__main__":
    plan = make_plan(event_data())
    if plan:
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            for key, value in plan.outputs().items():
                print(f"{key}={value}", file=output)
        print(f"Maintenance v{plan.version}: {plan.selected}, publish missing: {plan.publish}")
