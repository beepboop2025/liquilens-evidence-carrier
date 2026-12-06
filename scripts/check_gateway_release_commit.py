"""Bind a Registry publish to a released gateway commit on protected main.

The gateway image is built from a signed release commit, while protected main
usually advances to the merge commit that carries it. The Registry workflow
therefore names the release commit explicitly. This check accepts it only
when it is an ancestor of the protected main commit being run and no gateway
source path changed between the two, so the served gateway, the attested
image and protected main all describe the same gateway source.

The source path list is derived from the repository itself: the re-included
entries of the root ``.dockerignore`` allow-list (the image build context)
and the pull request path filter of the gateway container workflow, read at
both commits. An empty or unrecognised list fails closed.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

COMMIT = re.compile(r"^[0-9a-f]{40}$")
GATEWAY_WORKFLOW = ".github/workflows/gateway-container.yml"
DOCKERIGNORE = ".dockerignore"
PATH_FILTER_ITEM = re.compile(r'^      - "([^"]+)"$')
SAFE_PATH = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_./-]*$")


class GuardError(Exception):
    """The release commit cannot be bound to protected main."""


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "--no-optional-locks", *args],
        check=check,
        capture_output=True,
        text=True,
    )


def _normalise(pattern: str, origin: str) -> str:
    path = pattern
    if path.endswith("/**"):
        path = path[: -len("/**")]
    path = path.rstrip("/")
    if (
        not path
        or not SAFE_PATH.fullmatch(path)
        or ".." in path.split("/")
        or path.startswith("/")
    ):
        raise GuardError(
            f"unrecognised gateway source pattern in {origin}: {pattern!r}"
        )
    return path


def dockerignore_paths(text: str) -> list[str]:
    """Return the re-included paths of an allow-list ``.dockerignore``."""
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not lines or lines[0] != "**":
        raise GuardError(".dockerignore is not an allow-list starting with '**'")
    return [
        _normalise(line[1:], DOCKERIGNORE) for line in lines[1:] if line.startswith("!")
    ]


def workflow_paths(text: str) -> list[str]:
    """Return the pull request path filter of the gateway container workflow."""
    lines = text.splitlines()
    try:
        start = lines.index("  pull_request:")
    except ValueError as error:
        raise GuardError("gateway workflow has no pull_request trigger") from error
    if start + 1 >= len(lines) or lines[start + 1] != "    paths:":
        raise GuardError("gateway workflow pull_request trigger has no path filter")
    paths = []
    for line in lines[start + 2 :]:
        match = PATH_FILTER_ITEM.fullmatch(line)
        if match is None:
            break
        paths.append(_normalise(match.group(1), GATEWAY_WORKFLOW))
    if not paths:
        raise GuardError("gateway workflow path filter is empty")
    return paths


def _show(commit: str, path: str) -> str:
    result = _git("show", f"{commit}:{path}", check=False)
    if result.returncode != 0:
        raise GuardError(f"{path} is missing at {commit}")
    return result.stdout


def gateway_source_paths(*commits: str) -> list[str]:
    """Union of the gateway source paths declared at every given commit."""
    paths = {DOCKERIGNORE, GATEWAY_WORKFLOW}
    for commit in commits:
        declared = dockerignore_paths(_show(commit, DOCKERIGNORE))
        declared += workflow_paths(_show(commit, GATEWAY_WORKFLOW))
        if not declared:
            raise GuardError(f"no gateway source paths declared at {commit}")
        paths.update(declared)
    return sorted(paths)


def check(release_commit: str, main_commit: str) -> list[str]:
    """Raise unless ``release_commit`` is bound to ``main_commit``."""
    for name, value in (("release", release_commit), ("main", main_commit)):
        if not COMMIT.fullmatch(value):
            raise GuardError(f"{name} commit is not 40 lowercase hex digits")
    for value in (release_commit, main_commit):
        if _git("cat-file", "-e", f"{value}^{{commit}}", check=False).returncode:
            raise GuardError(f"commit {value} is not present in this checkout")
    ancestor = _git(
        "merge-base", "--is-ancestor", release_commit, main_commit, check=False
    )
    if ancestor.returncode != 0:
        raise GuardError("release commit is not an ancestor of protected main")
    paths = gateway_source_paths(release_commit, main_commit)
    if not paths:
        raise GuardError("gateway source path list is empty")
    diff = _git(
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--name-only",
        release_commit,
        main_commit,
        "--",
        *(f":(top,literal){path}" for path in paths),
        check=False,
    )
    if diff.returncode != 0:
        raise GuardError("git diff failed between release commit and main")
    changed = [line for line in diff.stdout.splitlines() if line]
    if changed:
        raise GuardError(
            "gateway source changed after the release commit: " + ", ".join(changed)
        )
    return paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--release-commit", required=True)
    parser.add_argument("--main-commit", required=True)
    args = parser.parse_args(argv)
    try:
        paths = check(args.release_commit, args.main_commit)
    except GuardError as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    print("gateway source paths unchanged since the release commit:")
    for path in paths:
        print(f"  {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
