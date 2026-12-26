"""Project GitHub's unresolved review ranges onto a local Git working tree."""

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from functools import cache
from pathlib import Path
from typing import Any

QUERY = """
query($owner:String!, $repo:String!, $pr:Int!, $endCursor:String) {
  repository(owner:$owner, name:$repo) {
    pullRequest(number:$pr) {
      headRefOid
      reviewThreads(first:100, after:$endCursor) {
        nodes {
          path line startLine diffSide startDiffSide subjectType isResolved isOutdated
          comments(first:1) { nodes { url } }
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""
HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,(\d+))? @@", re.M)
PR_URL = re.compile(
    r"https://github\.com/([\w.-]+)/([\w.-]+)/pull/([1-9]\d*)/?", re.ASCII
)


class InputError(Exception):
    """The review or local checkout could not be read reliably."""


def execute(args: list[str], cwd: Path | None = None) -> bytes:
    proc = subprocess.run(args, cwd=cwd, capture_output=True, check=False)
    if proc.returncode:
        raise InputError(
            proc.stderr.decode(errors="replace").strip() or f"{args[0]} failed"
        )
    return proc.stdout


def git(cwd: Path, *args: str) -> bytes:
    return execute(["git", "--literal-pathspecs", *args], cwd)


def review(url: str) -> tuple[str, list[dict[str, Any]]]:
    match = PR_URL.fullmatch(url)
    if not match:
        raise InputError("Expected https://github.com/OWNER/REPO/pull/NUMBER")
    owner, repo, number = match.groups()
    pages = json.loads(
        execute(
            [
                "gh",
                "api",
                "graphql",
                "--hostname",
                "github.com",
                "--paginate",
                "--slurp",
                "-f",
                f"query={QUERY}",
                "-f",
                f"owner={owner}",
                "-f",
                f"repo={repo}",
                "-F",
                f"pr={number}",
            ]
        )
    )
    head = ""
    threads: list[dict[str, Any]] = []
    for page in pages:
        pr = page["data"]["repository"]["pullRequest"]
        if not pr:
            raise InputError("Pull request not found")
        if head and head != pr["headRefOid"]:
            raise InputError("PR head changed during pagination. Run again.")
        head = pr["headRefOid"]
        threads.extend(t for t in pr["reviewThreads"]["nodes"] if not t["isResolved"])
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise InputError("GitHub returned no valid PR head")
    return head, threads


@dataclass(frozen=True)
class Edit:
    start: int
    removed: int
    added: int


@dataclass(frozen=True)
class Change:
    status: str
    edits: tuple[Edit, ...] = ()


def change_for(root: Path, head: str, path: str) -> Change:
    entry = git(root, "ls-tree", "-z", head, "--", path)
    if not entry.startswith((b"100644 blob ", b"100755 blob ")):
        return Change("unsupported-file")
    index = git(root, "ls-files", "-v", "-z", "--", path)
    if index and not index.startswith(b"H "):
        return Change("unavailable-index")
    attributes = git(root, "check-attr", "-z", "filter", "--", path)
    if attributes.split(b"\0")[-2] not in (b"unset", b"unspecified"):
        return Change("filtered")
    patch = git(
        root,
        "diff",
        "--no-relative",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--unified=0",
        "--inter-hunk-context=0",
        "--diff-algorithm=myers",
        "--output-indicator-new=+",
        "--output-indicator-old=-",
        "--output-indicator-context= ",
        head,
        "--",
        path,
    )
    header = patch.split(b"\n@@ ", 1)[0]
    if b"\ndeleted file mode " in header:
        return Change("missing-at-path")
    if b"\nBinary files " in header or b"\nGIT binary patch" in header:
        return Change("binary")
    edits = tuple(
        Edit(int(m[1]), int(m[2] or 1), int(m[3] or 1)) for m in HUNK.finditer(patch)
    )
    return Change("text", edits)


@dataclass(frozen=True)
class Location:
    path: str
    status: str
    url: str
    start: int | None = None
    end: int | None = None


def project(start: int, end: int, change: Change) -> tuple[str, int | None, int | None]:
    if change.status != "text":
        return change.status, None, None
    delta = 0
    for edit in change.edits:
        if edit.removed == 0:
            if edit.start >= end:
                break
            if edit.start >= start:
                return "edited", None, None
        elif edit.start > end:
            break
        elif edit.start + edit.removed > start:
            return "edited", None, None
        delta += edit.added - edit.removed
    return ("shifted" if delta else "current"), start + delta, end + delta


def locate(root: Path, head: str, threads: list[dict[str, Any]]) -> list[Location]:
    try:
        git(root, "merge-base", "--is-ancestor", head, "HEAD")
    except InputError as exc:
        raise InputError(
            "Check out the PR head or a descendant before running pr-linewalk."
        ) from exc

    @cache
    def cached(path: str) -> Change:
        return change_for(root, head, path)

    locations = []
    for thread in threads:
        path = thread["path"]
        comments = thread["comments"]["nodes"]
        url = comments[0]["url"] if comments else ""
        if thread["isOutdated"]:
            status = "outdated"
        elif thread["subjectType"] == "FILE":
            status = "file-level"
        elif thread["diffSide"] != "RIGHT" or thread["startDiffSide"] == "LEFT":
            status = "base-side"
        elif not thread["line"]:
            status = "unanchored"
        else:
            end = thread["line"]
            status, first, last = project(thread["startLine"] or end, end, cached(path))
            locations.append(Location(path, status, url, first, last))
            continue
        locations.append(Location(path, status, url))
    return locations


def render(loc: Location) -> str:
    path = loc.path if loc.path.isprintable() else json.dumps(loc.path)
    if loc.start is not None:
        path += f":{loc.start}"
        if loc.end != loc.start:
            path += f"-{loc.end}"
    return f"{loc.status}  {path}  {loc.url}".rstrip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", help="GitHub.com pull request URL")
    parser.add_argument(
        "--json", action="store_true", help="emit machine-readable locations"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if any thread lacks an exact local range",
    )
    args = parser.parse_args()
    try:
        root = Path(
            os.fsdecode(
                git(Path.cwd(), "rev-parse", "--show-toplevel")
                .removesuffix(b"\n")
                .removesuffix(b"\r")
            )
        )
        head, threads = review(args.pr)
        locations = locate(root, head, threads)
        if args.json:
            print(json.dumps({"head": head, "threads": [asdict(t) for t in locations]}))
        elif locations:
            for location in locations:
                print(render(location))
        else:
            print("No unresolved review threads.")
        return int(args.check and any(t.start is None for t in locations))
    except (OSError, InputError, ValueError, KeyError, TypeError) as exc:
        print(f"pr-linewalk: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
