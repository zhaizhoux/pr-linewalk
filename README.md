# pr-linewalk

Find the local lines for unresolved GitHub review threads after you edit a pull request.

- Projects single lines and multi-line ranges from the PR head onto staged, unstaged and locally committed changes.
- Reports a range as `edited` when a change overlaps it, with a link back to the discussion.
- Emits plain text for terminal use and JSON for editors or scripts.
- Uses Git and your existing GitHub CLI login. All requests to GitHub are read-only.

## Install

With Python 3.11+ and pipx:

```sh
pipx install git+https://github.com/zhaizhoux/pr-linewalk.git@v0.1.0
```

## Use

From a checkout of the PR head or a later commit on the same branch, pass the GitHub.com pull request URL. Git, a recent GitHub CLI with `gh api --slurp`, and an authenticated account with read access to the PR are required.

```sh
pr-linewalk https://github.com/pynamodb/PynamoDB/pull/1315
```

In a checkout of that PR at `d14307e`, one discussion pointed at line 9. Adding two lines to the top of the file moved that discussion to line 11. The matching output row from each run was:

```text
current  docs/release_notes.rst:9  https://github.com/pynamodb/PynamoDB/pull/1315#discussion_r4975111373
shifted  docs/release_notes.rst:11  https://github.com/pynamodb/PynamoDB/pull/1315#discussion_r4975111373
```

For scripts, add `--json`. The result contains the PR head commit and an array of unresolved threads. Each thread includes its path, status, discussion URL and inclusive local range (`start`, `end`). Unavailable coordinates are `null`. Add `--check` to exit with code 1 when any thread lacks a mapped range. Success returns 0. Input, Git or GitHub errors return 2.

## How positions are mapped

GitHub's review thread supplies the range on the PR head. The CLI checks that commit is an ancestor of the local HEAD, then reads a zero-context Git diff for each reviewed path. Changes before the range shift both endpoints. Insertions between its lines, replacements and deletions inside it produce `edited`. Repeated identical lines follow Git's choice of diff alignment. A mapped line identifies a location and says nothing about whether the feedback has been addressed.

Outdated threads, base-side ranges and file-level comments retain their discussion links. A deleted or renamed path is reported as `missing-at-path`. Binary changes, custom file filters, sparse or conflicted index entries and unsupported file types can also lack coordinates. Text output lists paths relative to the repository root.

## Development

```sh
python -m unittest discover -s tests -v
```
