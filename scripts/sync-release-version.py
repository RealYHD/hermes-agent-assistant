#!/usr/bin/env python3
"""Propagate a new Plugin (server-v*) version into every plugin-owned file.

This is the @semantic-release/exec prepare step for the Plugin release track.
It is invoked from the repository root as:

    python3 scripts/sync-release-version.py ${nextRelease.version}

Scope: Plugin/server-v* metadata ONLY. The Android track
(gradle/libs.versions.toml) and the CLI+UI track (desktop/**) are separate,
independently versioned surfaces and are deliberately never touched here.

Files updated (kept in lockstep, mirroring scripts/bump-plugin-version.sh):

    pyproject.toml                  [project].version
    plugin/relay/__init__.py        __version__
    plugin/plugin.yaml              version:
    plugin/dashboard/manifest.json  version
    plugin/dashboard/package.json   version
    plugin/dashboard/package-lock.json  version + packages[""].version

After writing, scripts/check-plugin-version-sync.py --expect <version> is run
so a partially synced tree fails the release instead of shipping.
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys

SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(-[a-zA-Z0-9.]+)?$")
REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]

# The @semantic-release/changelog plugin prepends the release-notes-generator
# output, whose heading uses the stock `## [X.Y.Z](compare) (date)` format.
# Normalize the freshly written top heading to this repo's convention
# (`## [Plugin X.Y.Z] - date`) so release-plugin.yml's heading check passes.
CHANGELOG_HEADING_RE = re.compile(
    r"^## \[(\d+\.\d+\.\d+(?:-[a-zA-Z0-9.]+)?)\](?:\([^)]*\))?(?: \((\d{4}-\d{2}-\d{2})\))?",
    re.MULTILINE,
)

REGEX_TARGETS: list[tuple[str, str, str]] = [
    ("pyproject.toml", r'^version *= *"[^"]*"', 'version = "{version}"'),
    (
        "plugin/relay/__init__.py",
        r'^__version__ *= *"[^"]*"',
        '__version__ = "{version}"',
    ),
    ("plugin/plugin.yaml", r"^version:\s*[^\s#]+", "version: {version}"),
]
JSON_TARGETS: list[tuple[str, bool]] = [
    ("plugin/dashboard/manifest.json", False),
    ("plugin/dashboard/package.json", False),
    ("plugin/dashboard/package-lock.json", True),
]


def replace_regex(rel_path: str, pattern: str, replacement: str, version: str) -> None:
    path = REPO_ROOT / rel_path
    text = path.read_text(encoding="utf-8")
    updated, count = re.subn(pattern, replacement.format(version=version), text, count=1, flags=re.MULTILINE)
    if count != 1:
        raise SystemExit(f"[x] failed to update version in {rel_path} (matched {count} times)")
    if updated != text:
        path.write_text(updated, encoding="utf-8")
        print(f"  [ok] {rel_path} -> {version}")
    else:
        print(f"  [--] {rel_path} already {version}")


def update_json_version(rel_path: str, package_lock: bool, version: str) -> None:
    path = REPO_ROOT / rel_path
    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    if data.get("version") == version and (
        not package_lock or data.get("packages", {}).get("", {}).get("version") == version
    ):
        print(f"  [--] {rel_path} already {version}")
        return
    data["version"] = version
    if package_lock:
        data.setdefault("packages", {}).setdefault("", {})["version"] = version
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"  [ok] {rel_path} -> {version}")


def rewrite_changelog_heading(version: str) -> None:
    path = REPO_ROOT / "CHANGELOG.md"
    if not path.is_file():
        print("  [--] CHANGELOG.md not found; skipping heading normalization")
        return
    text = path.read_text(encoding="utf-8")
    match = CHANGELOG_HEADING_RE.search(text)
    if match is None:
        if f"## [Plugin {version}]" in text:
            print(f"  [ok] CHANGELOG.md heading already normalized for {version}")
            return
        print("[x] CHANGELOG.md has no auto-generated release heading to normalize", file=sys.stderr)
        raise SystemExit(1)
    if match.group(1) != version:
        print(
            f"[x] CHANGELOG.md top heading is {match.group(1)}, expected {version}",
            file=sys.stderr,
        )
        raise SystemExit(1)
    released = match.group(2) or __import__("datetime").date.today().isoformat()
    updated = CHANGELOG_HEADING_RE.sub(
        f"## [Plugin {version}] - {released}", text, count=1
    )
    path.write_text(updated, encoding="utf-8")
    print(f"  [ok] CHANGELOG.md heading -> ## [Plugin {version}]")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: sync-release-version.py <new-version>", file=sys.stderr)
        return 2
    version = sys.argv[1]
    if not SEMVER_RE.match(version):
        print(f"[x] {version!r} is not valid SemVer (MAJOR.MINOR.PATCH[-prerelease])", file=sys.stderr)
        return 2

    print(f"Syncing Plugin version to {version}:")
    for rel_path, pattern, replacement in REGEX_TARGETS:
        if not (REPO_ROOT / rel_path).is_file():
            raise SystemExit(f"[x] missing {rel_path} - run from the repository root")
        replace_regex(rel_path, pattern, replacement, version)
    for rel_path, package_lock in JSON_TARGETS:
        if not (REPO_ROOT / rel_path).is_file():
            raise SystemExit(f"[x] missing {rel_path} - run from the repository root")
        update_json_version(rel_path, package_lock, version)

    rewrite_changelog_heading(version)

    check = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/check-plugin-version-sync.py"), "--expect", version],
        cwd=REPO_ROOT,
    )
    if check.returncode != 0:
        print("[x] plugin version metadata failed to sync", file=sys.stderr)
        return check.returncode
    print(f"[ok] Plugin version metadata synced to {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
