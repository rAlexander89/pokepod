"""Read-only git history for agents, with a real temporary repo (several commits, a rename, two authors) and no network."""

import os
import subprocess

import pytest

from pokepod.adapters.runner.history import GitHistory, HistoryError
from pokepod.adapters.runner.toolbox import WorktreeToolbox
from tests.builders import git

KEY = "ABC-1"


def commit(repo, msg, author="Ann <ann@x.test>", when=""):
    name, email = author.split(" <")
    env = {**os.environ, "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email.rstrip(">"),
           "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email.rstrip(">")}
    if when:
        env.update(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "commit", "-q", "-m", msg], cwd=repo, check=True, env=env)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(["init", "-q", "-b", "main"], r)
    (r / "old.txt").write_text("one\ntwo\nthree\n")
    commit(r, "add old.txt", "Ann <ann@x.test>", when="2020-01-01T00:00:00")
    git(["mv", "old.txt", "new.txt"], r)
    commit(r, "rename old.txt to new.txt", "Ann <ann@x.test>")
    (r / "new.txt").write_text("one\nTWO\nthree\nfour\n")
    commit(r, "change line two and add four", "Bob <bob@x.test>")
    (r / "other.txt").write_text("x\n")
    commit(r, "add other", "Bob <bob@x.test>")
    git(["update-ref", "refs/remotes/origin/main", "main"], r)
    git(["checkout", "-q", "-b", f"pp-{KEY}"], r)
    (r / "other.txt").write_text("y\n")
    commit(r, f"{KEY}: change other", "Ann <ann@x.test>")
    (r / "extra.txt").write_text("z\n")
    commit(r, f"{KEY}: add extra", "Ann <ann@x.test>")
    return r


@pytest.fixture
def h(repo):
    return GitHistory(repo, KEY)


def refs_and_index(repo):
    return (git(["for-each-ref"], repo), git(["rev-parse", "HEAD"], repo), git(["ls-files", "-s"], repo),
            git(["status", "--porcelain"], repo), (repo / ".git" / "index").read_bytes())


def test_log_lists_commits_newest_first_with_author_date_subject(h):
    out = h.log()
    lines = out["text"].splitlines()
    assert len(lines) == 6 and f"{KEY}: add extra" in lines[0] and "add old.txt" in lines[-1]
    assert "Ann" in lines[0] and "Bob" in out["text"] and out["truncated"] is False
    assert len(lines[0].split("\t")[0]) >= 7  # short id


def test_log_follows_a_path_across_a_rename_and_filters(h):
    subjects = h.log(path="new.txt")["text"]
    assert "rename old.txt" in subjects and "add old.txt" in subjects and "change line two" in subjects and "other" not in subjects
    assert h.log(author="Bob")["text"].count("\n") == 1 or len(h.log(author="Bob")["text"].splitlines()) == 2
    assert "add other" in h.log(grep="add other")["text"] and "change line" not in h.log(grep="add other")["text"]
    assert "add old.txt" not in h.log(since="2021-01-01")["text"] and "add other" in h.log(since="2021-01-01")["text"]
    assert len(h.log(n=2)["text"].splitlines()) == 2


def test_log_n_is_capped_and_says_when_more_exist(h):
    out = h.log(n=2)
    assert out["truncated"] is True and "more" in out["note"]
    assert GitHistory.MAX_COMMITS == 200
    assert len(h.log(n=100000)["text"].splitlines()) == 6  # clamped, no error
    assert len(h.log(n=-5)["text"].splitlines()) == 1


def test_blame_gives_commit_author_date_and_summary_per_line_across_the_rename(h):
    out = h.blame("new.txt")
    rows = out["text"].splitlines()
    assert len(rows) == 4
    assert "Ann" in rows[0] and "add old.txt" in rows[0] and "one" in rows[0]
    assert "Bob" in rows[1] and "change line two" in rows[1] and "TWO" in rows[1]
    ranged = h.blame("new.txt", start=2, end=3)["text"].splitlines()
    assert len(ranged) == 2 and "TWO" in ranged[0] and "three" in ranged[1]
    assert len(h.blame("new.txt", start=4)["text"].splitlines()) == 1


def test_blame_of_a_missing_file_or_range_is_a_clear_error(h):
    with pytest.raises(HistoryError):
        h.blame("nope.txt")
    with pytest.raises(HistoryError):
        h.blame("new.txt", start=99, end=120)


def test_show_gives_the_message_and_the_diff_or_one_files_part(h, repo):
    sha = git(["log", "-1", "--format=%H", "--grep=change line two"], repo)
    full = h.show(sha[:10])["text"]
    assert "change line two" in full and "Bob" in full and "+TWO" in full
    one = h.show(sha, path="new.txt")["text"]
    assert "+TWO" in one and "change line two" in one
    assert "other.txt" not in h.show(sha, path="new.txt")["text"]
    assert f"{KEY}: add extra" in h.show(f"refs/heads/pp-{KEY}")["text"]
    assert "add other" in h.show("origin/main")["text"]


def test_show_is_capped_and_says_so(repo):
    (repo / "big.txt").write_text("".join(f"line {i}\n" for i in range(20000)))
    commit(repo, "a big file")
    out = GitHistory(repo, KEY).show("HEAD")
    assert out["truncated"] is True and len(out["text"]) <= GitHistory.MAX_CHARS + 300 and "truncated" in out["note"]


def test_branch_commits_are_what_the_branch_adds_on_origin_main(h):
    out = h.branch_commits()
    lines = out["text"].splitlines()
    assert len(lines) == 2 and f"{KEY}: add extra" in lines[0] and f"{KEY}: change other" in lines[1]


def test_branch_commits_without_origin_main_says_so(tmp_path):
    r = tmp_path / "r"; r.mkdir()
    git(["init", "-q", "-b", "main"], r)
    (r / "a").write_text("1"); commit(r, "base")
    git(["checkout", "-q", "-b", f"pp-{KEY}"], r)
    with pytest.raises(HistoryError, match="origin/main"):
        GitHistory(r, KEY).branch_commits()


# --- safety -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("call", [
    lambda h: h.log(path="-p"), lambda h: h.log(author="--all"), lambda h: h.log(grep="-x"), lambda h: h.log(since="--output=/tmp/x"),
    lambda h: h.blame("-x"), lambda h: h.show("-p"), lambda h: h.show("HEAD", path="--output=/tmp/x"),
    lambda h: h.show("--output=/tmp/pwn"),
])
def test_an_argument_that_starts_with_a_dash_is_refused(h, call):
    with pytest.raises(HistoryError, match="start with"):
        call(h)


@pytest.mark.parametrize("ref", ["refs/heads/main", "refs/tags/v1", "origin/other", "HEAD~1", "main", "HEAD^", "pp-ABC-1..main",
                                 "refs/remotes/origin/pp-X", "stash@{0}", "xyz", "abc", "a" * 41, "refs/heads/pp-../x", "pp-A B"])
def test_a_ref_outside_the_allowed_set_is_refused(h, ref):
    with pytest.raises(HistoryError):
        h.show(ref)


def test_a_hex_id_that_is_not_a_commit_here_is_refused(h):
    with pytest.raises(HistoryError):
        h.show("deadbeef")


@pytest.mark.parametrize("path", ["../outside.txt", "a/../../outside.txt", "/etc/passwd", "sub/../../x"])
def test_a_path_outside_the_worktree_is_refused(h, path):
    for call in (lambda: h.log(path=path), lambda: h.blame(path), lambda: h.show("HEAD", path=path)):
        with pytest.raises(HistoryError, match="outside"):
            call()


def test_a_symlink_out_of_the_worktree_is_refused(h, repo, tmp_path):
    (tmp_path / "secret.txt").write_text("s\n")
    (repo / "link.txt").symlink_to(tmp_path / "secret.txt")
    with pytest.raises(HistoryError, match="outside"):
        h.blame("link.txt")
    with pytest.raises(HistoryError, match="outside"):
        h.log(path="link.txt")


def test_no_tool_changes_refs_or_index(h, repo):
    sha = git(["rev-parse", "HEAD"], repo)
    before = refs_and_index(repo)
    h.log(), h.log(path="new.txt", n=3), h.blame("new.txt"), h.show(sha), h.show(sha, path="new.txt"), h.branch_commits()
    assert refs_and_index(repo) == before


def test_a_repo_config_cannot_turn_on_an_external_diff_or_pager(h, repo, tmp_path):
    marker = tmp_path / "ran"
    (repo / "x.sh").write_text(f"#!/bin/sh\ntouch {marker}\n")
    os.chmod(repo / "x.sh", 0o755)
    git(["config", "diff.external", str(repo / "x.sh")], repo)
    git(["config", "core.pager", f"touch {marker}; cat"], repo)
    git(["config", "core.fsmonitor", f"touch {marker}"], repo)
    h.show("HEAD"), h.log(), h.blame("new.txt")
    assert not marker.exists()


def test_the_toolbox_offers_the_four_tools(repo):
    t = WorktreeToolbox(worktree=repo, key=KEY)
    assert t.git_log()["text"] and t.git_blame("new.txt")["text"] and t.git_show("HEAD")["text"] and t.git_branch_commits()["text"]
    with pytest.raises(ValueError):
        WorktreeToolbox(worktree=None, key=KEY).git_log()


def test_blame_is_capped_per_call_and_says_so(repo):
    (repo / "long.txt").write_text("".join(f"l{i}\n" for i in range(1000)))
    commit(repo, "a long file")
    out = GitHistory(repo, KEY).blame("long.txt")
    assert out["truncated"] is True and "start" in out["note"] and len(out["text"].splitlines()) <= GitHistory.MAX_BLAME_LINES
    assert GitHistory(repo, KEY).blame("long.txt", start=401, end=402)["truncated"] is False
