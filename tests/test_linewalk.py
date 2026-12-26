import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from pr_linewalk import (
    Change,
    Edit,
    InputError,
    Location,
    change_for,
    git,
    locate,
    main,
    project,
    render,
    review,
)

URL = "https://github.com/example/demo/pull/17"


def thread(**fields: Any) -> dict[str, Any]:
    return dict(
        {
            "path": "notes.txt",
            "line": 3,
            "startLine": 2,
            "isResolved": False,
            "isOutdated": False,
            "diffSide": "RIGHT",
            "startDiffSide": "RIGHT",
            "subjectType": "LINE",
            "comments": {"nodes": [{"url": URL + "#discussion_r42"}]},
        },
        **fields,
    )


class MappingTests(unittest.TestCase):
    def test_insert_boundaries(self) -> None:
        for after, expected in [
            (0, ("shifted", 4, 6)),
            (1, ("shifted", 4, 6)),
            (2, ("edited", None, None)),
            (3, ("edited", None, None)),
            (4, ("current", 2, 4)),
        ]:
            with self.subTest(after=after):
                self.assertEqual(
                    project(2, 4, Change("text", (Edit(after, 0, 2),))), expected
                )

    def test_replace_boundaries(self) -> None:
        for start, removed, added, expected in [
            (1, 2, 0, ("shifted", 1, 2)),
            (2, 2, 2, ("edited", None, None)),
            (3, 2, 0, ("edited", None, None)),
            (4, 1, 1, ("edited", None, None)),
            (5, 2, 3, ("current", 3, 4)),
        ]:
            with self.subTest(start=start):
                self.assertEqual(
                    project(3, 4, Change("text", (Edit(start, removed, added),))),
                    expected,
                )

    def test_disjoint_edits(self) -> None:
        self.assertEqual(
            project(6, 6, Change("text", (Edit(2, 1, 0), Edit(4, 0, 3)))),
            ("shifted", 8, 8),
        )

    def test_escaped_output(self) -> None:
        self.assertEqual(
            render(Location("a\nb", "shifted", URL, 3, 5)),
            f'shifted  "a\\nb":3-5  {URL}',
        )


class ReviewTests(unittest.TestCase):
    def test_pagination_and_resolved_filter(self) -> None:
        def page(head: str, threads: list[dict[str, Any]]) -> dict[str, Any]:
            return {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "headRefOid": head,
                            "reviewThreads": {"nodes": threads},
                        }
                    }
                }
            }

        sha = "1" * 40
        pages = [page(sha, [thread(isResolved=True)]), page(sha, [thread()])]
        with patch(
            "pr_linewalk.execute", return_value=json.dumps(pages).encode()
        ) as cmd:
            self.assertEqual(review(URL), (sha, [thread()]))
            self.assertIn("--paginate", cmd.call_args.args[0])
        pages[1] = page("2" * 40, [])
        with (
            patch("pr_linewalk.execute", return_value=json.dumps(pages).encode()),
            self.assertRaisesRegex(InputError, "head changed"),
        ):
            review(URL)

    def test_invalid_url(self) -> None:
        with self.assertRaises(InputError):
            review("elsewhere/pull/1")


class WorkingTreeTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root / "notes.txt"
        self.original = b"first\nsecond\nthird\nfourth\n"
        self.file.write_bytes(self.original)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.org")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.autocrlf", "false")
        self.git("add", "notes.txt")
        self.git("commit", "-qm", "Fixture")
        self.head = self.git("rev-parse", "HEAD").decode().strip()

    def git(self, *args: str) -> bytes:
        return git(self.root, *args)

    def location(self, **fields: Any) -> Location:
        return locate(self.root, self.head, [thread(**fields)])[0]

    def test_clean_and_repeated_threads(self) -> None:
        with patch("pr_linewalk.change_for", wraps=change_for) as lookup:
            got = locate(self.root, self.head, [thread(), thread(startLine=None)])
            self.assertEqual(lookup.call_count, 1)
            self.assertEqual([(t.start, t.end) for t in got], [(2, 3), (3, 3)])

    def test_staged_and_unstaged_edits(self) -> None:
        self.file.write_bytes(b"intro\n" + self.original)
        self.git("add", "notes.txt")
        self.file.write_bytes(b"more\nintro\n" + self.original)
        self.assertEqual(self.location().start, 4)
        self.assertEqual(self.location().end, 5)
        self.file.write_bytes(b"first\nsecond\ninsert\nthird\nfourth\n")
        self.assertEqual(self.location().status, "edited")

    def test_committed_edits_at_descendant(self) -> None:
        self.file.write_bytes(b"add\n" + self.original)
        self.git("commit", "-qam", "Add introduction")
        self.assertEqual(self.location().start, 3)

    def test_modified_line(self) -> None:
        self.file.write_bytes(self.original.replace(b"second", b"replacement"))
        self.assertIsNone(self.location().start)

    def test_deletion(self) -> None:
        self.file.unlink()
        self.assertEqual(self.location().status, "missing-at-path")

    def test_staged_rename(self) -> None:
        self.git("mv", "notes.txt", "renamed.txt")
        self.assertEqual(self.location().status, "missing-at-path")

    def test_binary_and_hidden_index(self) -> None:
        self.file.write_bytes(b"\x00bin")
        self.assertEqual(self.location().status, "binary")
        self.git("update-index", "--assume-unchanged", "notes.txt")
        self.assertEqual(self.location().status, "unavailable-index")

    def test_absent_blob(self) -> None:
        self.assertEqual(self.location(path="untracked.txt").status, "unsupported-file")

    def test_custom_filter(self) -> None:
        (self.root / ".gitattributes").write_text("notes.txt filter=custom\n")
        self.assertEqual(self.location().status, "filtered")

    def test_literal_pathspec(self) -> None:
        path = "[review].txt"
        (self.root / path).write_bytes(self.original)
        self.git("add", path)
        self.git("commit", "-qm", "Add literal filename")
        self.head = self.git("rev-parse", "HEAD").decode().strip()
        (self.root / path).write_bytes(b"start\n" + self.original)
        self.assertEqual(self.location(path=path).start, 3)

    def test_inexact_remote_positions(self) -> None:
        cases: list[tuple[dict[str, Any], str]] = [
            ({"isOutdated": True}, "outdated"),
            ({"subjectType": "FILE"}, "file-level"),
            ({"diffSide": "LEFT"}, "base-side"),
            ({"startDiffSide": "LEFT"}, "base-side"),
            ({"line": None}, "unanchored"),
        ]
        for fields, status in cases:
            with self.subTest(fields=fields):
                loc = self.location(**fields)
                self.assertEqual((loc.status, loc.start), (status, None))

    def test_unrelated_head(self) -> None:
        with self.assertRaisesRegex(InputError, "Check out the PR head"):
            locate(self.root, "0" * 40, [])

    def test_cli_json_and_check(self) -> None:
        output = io.StringIO()
        with (
            patch(
                "pr_linewalk.review",
                return_value=(self.head, [thread(), thread(isOutdated=True)]),
            ),
            patch("sys.argv", ["pr-linewalk", URL, "--json", "--check"]),
            patch("pathlib.Path.cwd", return_value=self.root),
            redirect_stdout(output),
        ):
            self.assertEqual(main(), 1)
        self.assertEqual(json.loads(output.getvalue())["threads"][0]["start"], 2)

    def test_cli_no_threads(self) -> None:
        with (
            patch("pr_linewalk.review", return_value=(self.head, [])),
            patch("sys.argv", ["pr-linewalk", URL]),
            patch("pathlib.Path.cwd", return_value=self.root),
            redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(main(), 0)
            self.assertIn("No unresolved", out.getvalue())

    def test_cli_error(self) -> None:
        with (
            patch("pr_linewalk.review", side_effect=InputError("test error")),
            patch("sys.argv", ["pr-linewalk", URL]),
            patch("pathlib.Path.cwd", return_value=self.root),
            redirect_stderr(io.StringIO()) as out,
        ):
            self.assertEqual(main(), 2)
            self.assertIn("test error", out.getvalue())
