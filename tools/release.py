#!/usr/bin/env python3
"""
release.py

Releases dev. Run it in the checkout of main:

    uv run tools/release.py alpha      # or beta, rc, final

It brings main up to dev, works out the next version from the commits and shows it for
confirmation. After that it needs no input: it runs pre-commit and the tests, commits and
tags the version, pushes, creates the GitHub release and merges main back into dev.

If a step before the version commit fails, fix the cause and run it again. If a later one
fails, the release is only partly out: run that command and the ones after it by hand.
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parents[1]
RELEASE_JSON_PATH = REPO_ROOT / "data" / "release.json"
GITHUB_ACCOUNT = "not-sekiun"


def run(*command: str) -> None:
    print(f"\n$ {subprocess.list2cmdline(command)}", flush=True)
    if subprocess.run(command, cwd=REPO_ROOT).returncode != 0:
        sys.exit("\nStopped: the command above failed.")


def read(*command: str) -> str:
    result = subprocess.run(
        command, cwd=REPO_ROOT, stdout=subprocess.PIPE, encoding="utf-8"
    )
    if result.returncode != 0:
        sys.exit(f"\nStopped: `{subprocess.list2cmdline(command)}` failed.")
    return result.stdout.strip()


def ask_for_codename(version: str) -> str:
    while True:
        if codename := input(f"New codename for {version}: ").strip():
            return codename


def main() -> None:
    parser = argparse.ArgumentParser(description="Release dev on main.")
    parser.add_argument("kind", choices=["alpha", "beta", "rc", "final"])
    kind = parser.parse_args().kind

    # The release notes can hold characters that a redirected Windows output cannot.
    sys.stdout.reconfigure(encoding="utf-8")  # ty: ignore[unresolved-attribute]

    if read("git", "branch", "--show-current") != "main":
        sys.exit("Stopped: run this in the checkout of main.")
    if read("git", "status", "--porcelain"):
        sys.exit("Stopped: commit or remove the changes in this checkout first.")
    dev_checkout = read(
        "git", "for-each-ref", "--format=%(worktreepath)", "refs/heads/dev"
    )
    if not dev_checkout:
        sys.exit("Stopped: dev is not checked out in any worktree.")
    github_token = read("gh", "auth", "token", "--user", GITHUB_ACCOUNT)

    run("git", "merge", "--ff-only", "dev")
    # Fails now rather than after the tests if GitHub has commits that are missing here.
    run("git", "push", "--dry-run", "origin", "main", "dev")
    run("uv", "sync", "--all-packages")

    release = json.loads(RELEASE_JSON_PATH.read_text(encoding="utf-8"))
    current_version = release["version"]
    # Without the tag, commitizen would count every commit ever made as new.
    if not read("git", "tag", "--list", f"v{current_version}"):
        sys.exit(f"Stopped: the current version has no tag v{current_version}.")

    if kind == "final":
        # The last prerelease may become the final version as it is.
        bump = ["uv", "run", "cz", "bump", "--allow-no-commit"]
    else:
        bump = ["uv", "run", "cz", "bump", "--prerelease", kind]
    version = read(*bump, "--get-next")
    tag = f"v{version}"
    # Shows the changelog entry, and fails if there is nothing to release.
    run(*bump, "--dry-run")

    codename = release["codename"]
    if Version(version).release[:2] != Version(current_version).release[:2]:
        codename = ask_for_codename(version=version)
    print(f"\n{current_version} ({release['codename']}) -> {version} ({codename})")
    if input("Test and publish this release? [y/N]: ").strip().lower() != "y":
        sys.exit("Stopped: nothing was released.")

    run("uv", "run", "pre-commit", "run", "--all-files")
    run("uv", "run", "pytest", "--tb=short")

    release["version"] = version
    release["codename"] = codename
    release["datetime_released"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    RELEASE_JSON_PATH.write_text(json.dumps(release, indent=4) + "\n", encoding="utf-8")
    # Commits release.json too, since commitizen commits every changed file.
    run(*bump)

    run("git", "push", "--atomic", "origin", "main", tag)
    notes = read("uv", "run", "cz", "changelog", tag, "--dry-run")
    publish = ["gh", "release", "create", tag, "--verify-tag", "--title", tag]
    if kind != "final":
        publish.append("--prerelease")
    # gh uses this account whichever one is active.
    os.environ["GH_TOKEN"] = github_token
    run(*publish, "--notes", notes)

    run("git", "-C", dev_checkout, "merge", "--no-edit", "main")
    run("git", "push", "origin", "dev")
    print(f"\nReleased {tag}.")


if __name__ == "__main__":
    main()
