"""What git shows of the lines Dev wrote, on a repo with scripted later commits: an untouched line, a rewrite, a reformat, a move,
a revert, and a ticket whose commits are not in the repo."""

import subprocess
from pathlib import Path

import pytest

from pokepod.adapters.workspace.blame import BlameReader
from pokepod.domain.execution import outcomes

DAY = outcomes.DAY
T0 = 1_700_000_000


def git(repo, *args, when=None):
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(repo)}
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"{when} +0000"
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env).stdout.strip()


def commit(repo, files: dict, message, day):
    for name, text in files.items():
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message, when=T0 + day * DAY)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def story(tmp_path):
    """Dev adds six lines to search.py and two to docs.md on day 1. Later: a reformat (day 10), a rewrite of one line by a
    refactor (day 12), a fix that rewrites another (day 20), and a revert of the docs (day 40)."""
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    base = commit(r, {"search.py": "# search\n", "docs.md": "# docs\n"}, "start", 0)
    dev = commit(r, {"search.py": "# search\n" + "".join(f"def f{i}():\n    return {i}\n" for i in range(3)),
                     "docs.md": "# docs\nuse f0\nuse f1\n"}, "feat: search by title", 1)
    ids = {"base": base, "dev": dev}
    ids["format"] = commit(r, {"search.py": (r / "search.py").read_text().replace("    return", "        return")},
                           "style: wider indent", 10)
    ids["refactor"] = commit(r, {"search.py": (r / "search.py").read_text().replace("def f0():", "def f0(x=None):")},
                             "refactor: f0 takes an argument", 12)
    ids["fix"] = commit(r, {"search.py": (r / "search.py").read_text().replace("return 1", "return 11")},
                        "fix: f1 returned the wrong number", 20)
    ids["revert"] = commit(r, {"docs.md": "# docs\n"}, "Revert the docs", 40)
    return r, ids


def test_what_dev_wrote_is_counted_from_its_commits(story):
    r, ids = story
    assert BlameReader(r).written([ids["dev"]]) == {"search.py": 6, "docs.md": 2}


def test_a_week_on_nothing_has_changed(story):
    r, ids = story
    got = BlameReader(r).check([ids["dev"]], T0 + 1 * DAY, 7)
    assert got["written"] == 8 and got["surviving"] == 8 and got["survival"] == 1.0 and got["rewritten"] == 0 and got["fixes"] == 0


def test_a_reformat_is_not_churn_and_a_rewrite_and_a_revert_are(story):
    r, ids = story
    reader = BlameReader(r)
    day30 = reader.check([ids["dev"]], T0 + 1 * DAY, 30)  # as of day 31: the reformat, the refactor and the fix are in
    # the reformat (blame -w) leaves the lines Dev's; the refactor took one line and the fix took one
    assert day30["surviving"] == 6 and day30["rewritten"] == 2 and day30["fixes"] == 1 and day30["written"] == 8
    day90 = reader.check([ids["dev"]], T0 + 1 * DAY, 90)  # the revert is in too
    assert day90["surviving"] == 4 and day90["rewritten"] == 4 and day90["fixes"] == 2
    assert day90["survival"] == 0.5 and day90["unattributable"] == 0


def test_an_ignored_bulk_format_commit_is_not_counted(story):
    r, ids = story
    reader = BlameReader(r)
    # a bulk change that rewrites the words takes the lines; listing its commit as ignored gives them back
    bulk = commit(r, {"search.py": (r / "search.py").read_text().replace("return", "yield")}, "style: bulk", 50)
    before = reader.check([ids["dev"]], T0 + 1 * DAY, 90)
    (r / ".git-blame-ignore-revs").write_text(bulk + "\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "ignore the bulk format", when=T0 + 51 * DAY)
    after = reader.check([ids["dev"]], T0 + 1 * DAY, 90)
    assert before["surviving"] == 2 and after["surviving"] == 4  # listed in .git-blame-ignore-revs, its lines go back to Dev


def test_a_file_that_is_gone_is_not_traced_and_is_said_so(story):
    r, ids = story
    git(r, "rm", "-q", "docs.md")
    git(r, "commit", "-qm", "remove docs", when=T0 + 45 * DAY)
    got = BlameReader(r).check([ids["dev"]], T0 + 1 * DAY, 90)
    assert got["unattributable"] == 2 and got["traced"] == 6


def test_commits_that_are_not_in_this_repo_say_nothing(story):
    r, _ = story
    assert BlameReader(r).check(["f" * 40], T0, 30) is None
    assert BlameReader(r).check([], T0, 30) is None


def test_a_squash_merge_leaves_the_commits_on_a_side_branch_and_says_nothing(tmp_path):
    r = tmp_path / "squash"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    commit(r, {"a.py": "x\n"}, "start", 0)
    git(r, "checkout", "-qb", "feature")
    side = commit(r, {"a.py": "x\ny\nz\n"}, "feat: add y and z", 1)
    git(r, "checkout", "-q", "main")
    git(r, "merge", "--squash", "feature")
    git(r, "commit", "-qm", "feat: add y and z (squashed)", when=T0 + 2 * DAY)
    assert BlameReader(r).has(side) and BlameReader(r).check([side], T0 + 2 * DAY, 7) is None


def test_commits_naming_a_ticket_are_found_in_git_for_a_record_that_did_not_list_them(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    commit(r, {"a.py": "a\n"}, "start", 0)
    one = commit(r, {"a.py": "a\nb\n"}, "ABC-7: add b", 1)
    two = commit(r, {"a.py": "a\nb\nc\n"}, "ABC-7: add c", 2)
    commit(r, {"a.py": "a\nb\nc\nd\n"}, "ABC-70: a different ticket", 2)  # a longer key is not this one
    commit(r, {"a.py": "a\nb\nc\nd\ne\n"}, "ABC-7: a late follow-up, well after the merge", 30)
    git(r, "checkout", "-q", "-b", "side")
    git(r, "merge", "--no-ff", "-q", "-m", "Merge ABC-7", "main", when=T0 + 2 * DAY)  # a merge commit is not Dev's own
    reader = BlameReader(r)
    assert reader.commits_for("ABC-7", T0 + 3 * DAY) == [one, two]  # oldest first, nothing after the merge, no merge commits
    assert reader.commits_for("ABC-8", T0 + 3 * DAY) == [] and reader.commits_for("", T0) == []
