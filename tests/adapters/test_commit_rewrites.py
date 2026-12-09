"""Commits on a ticket's own local branch: the key on every commit, reword, squash and repair, with real git and no network.
Nothing is ever rewritten once a branch is pushed or has a pull request."""

import pytest

from tests.builders import git
from pokepod.adapters.runner.commits import BranchRewriter, CommitError
from pokepod.domain.delivery import commit_format
from pokepod.adapters.runner.toolbox import WorktreeToolbox

KEY = "ABC-1"


@pytest.fixture
def wt(tmp_path):
    """A repo whose main is as GitHub last had it, and a worktree on the ticket's own branch pp-ABC-1."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(["init", "-q", "-b", "main"], repo)
    git(["config", "user.email", "t@example.test"], repo)
    git(["config", "user.name", "t"], repo)
    (repo / "a.txt").write_text("base\n")
    git(["add", "-A"], repo)
    git(["commit", "-q", "-m", "base"], repo)
    git(["update-ref", "refs/remotes/origin/main", "main"], repo)
    path = tmp_path / "wt"
    git(["worktree", "add", "-q", "-b", f"pp-{KEY}", str(path)], repo)
    return path


def commit_file(wt, name, text, subject):
    (wt / name).write_text(text)
    git(["add", "-A"], wt)
    git(["commit", "-q", "-m", subject], wt)


def subjects(wt):
    return git(["log", "--format=%s", "origin/main..HEAD"], wt).splitlines()


def push_mark(wt):
    git(["update-ref", f"refs/remotes/origin/pp-{KEY}", "HEAD"], wt)  # what a push leaves behind


# --- the `KEY: message` choice puts the key on every commit (#29; the default is in test_commit_rules.py) ---------------------------------------------------------------

def test_a_normal_commit_gets_the_ticket_key(wt):
    (wt / "b.txt").write_text("x")
    WorktreeToolbox(worktree=wt, key=KEY, commit_style="key").commit("chore(deps): remove unused package")
    assert subjects(wt) == [f"{KEY}: chore(deps): remove unused package"]


def test_a_message_that_already_names_the_key_is_left_alone(wt):
    (wt / "b.txt").write_text("x")
    WorktreeToolbox(worktree=wt, key=KEY, commit_style="key").commit(f"fix({KEY}): the search box")
    assert subjects(wt) == [f"fix({KEY}): the search box"]


def test_a_merge_commit_still_gets_the_key_and_conflict_markers_still_block(wt):
    git(["checkout", "-q", "main"], wt.parent / "repo")
    (wt.parent / "repo" / "a.txt").write_text("theirs\n")
    git(["commit", "-qam", "main moves"], wt.parent / "repo")
    git(["update-ref", "refs/remotes/origin/main", "main"], wt.parent / "repo")
    (wt / "a.txt").write_text("mine\n")
    git(["commit", "-qam", f"{KEY}: mine"], wt)
    import subprocess
    subprocess.run(["git", "merge", "origin/main", "-m", "merge main"], cwd=wt, capture_output=True)
    toolbox = WorktreeToolbox(worktree=wt, key=KEY, commit_style="key")
    with pytest.raises(RuntimeError, match="conflict markers"):
        toolbox.commit("resolve")
    (wt / "a.txt").write_text("both\n")
    toolbox.commit("resolve the conflict")
    assert subjects(wt)[0] == f"{KEY}: resolve the conflict"


def test_the_key_style_adds_it_once():
    def with_key(key, message):
        return commit_format.build(key, message, commit_format.Rules(), "key")

    assert with_key(KEY, "x") == f"{KEY}: x" and with_key(KEY, f"{KEY}: x") == f"{KEY}: x" and with_key(KEY, f"x ({KEY})") == f"x ({KEY})"


# --- reword and squash (#30) ----------------------------------------------------------------------------------------------

def test_reword_changes_the_tip_message_adds_the_key_and_returns_old_and_new_ids(wt):
    commit_file(wt, "b.txt", "1", f"{KEY}: first")
    commit_file(wt, "c.txt", "2", "second, with no key")
    old, new = WorktreeToolbox(worktree=wt, key=KEY, commit_style="key").reword_commit("second, reworded")
    assert subjects(wt) == [f"{KEY}: second, reworded", f"{KEY}: first"] and old != new and git(["rev-parse", "HEAD"], wt) == new
    assert (wt / "c.txt").read_text() == "2"                                        # only the message changed


def test_squash_makes_every_commit_since_main_one_commit_with_the_message_and_the_key(wt):
    commit_file(wt, "b.txt", "1", f"{KEY}: one")
    commit_file(wt, "c.txt", "2", f"{KEY}: two")
    commit_file(wt, "d.txt", "3", "three")
    old, new = WorktreeToolbox(worktree=wt, key=KEY, commit_style="key").squash_branch("add the three files")
    assert subjects(wt) == [f"{KEY}: add the three files"] and old != new
    assert all((wt / n).exists() for n in ("b.txt", "c.txt", "d.txt")) and git(["status", "--porcelain"], wt) == ""
    assert git(["rev-list", "--count", "origin/main..HEAD"], wt) == "1"


def test_squash_puts_the_branch_back_if_the_commit_fails(wt, tmp_path):
    commit_file(wt, "b.txt", "1", f"{KEY}: one")
    commit_file(wt, "c.txt", "2", f"{KEY}: two")
    hook = wt.parent / "repo" / ".git" / "hooks" / "commit-msg"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    before = git(["rev-parse", "HEAD"], wt)
    with pytest.raises(CommitError, match="could not commit the squash"):
        WorktreeToolbox(worktree=wt, key=KEY, commit_style="key").squash_branch("whatever")
    assert git(["rev-parse", "HEAD"], wt) == before and subjects(wt) == [f"{KEY}: two", f"{KEY}: one"]


# --- the guard: one place, every operation --------------------------------------------------------------------------------

@pytest.mark.parametrize("operation", ["reword_commit", "squash_branch", "repair_commit_keys"])
def test_a_pushed_branch_is_never_rewritten(wt, operation):
    commit_file(wt, "b.txt", "1", "no key here")
    push_mark(wt)
    before = git(["rev-parse", "HEAD"], wt)
    toolbox = WorktreeToolbox(worktree=wt, key=KEY, commit_style="key")
    with pytest.raises(CommitError, match="has been pushed"):
        getattr(toolbox, operation)(*(() if operation == "repair_commit_keys" else ("new message",)))
    assert git(["rev-parse", "HEAD"], wt) == before


@pytest.mark.parametrize("operation", ["reword_commit", "squash_branch"])
def test_only_this_tickets_own_branch_can_be_rewritten(wt, operation):
    commit_file(wt, "b.txt", "1", f"{KEY}: one")
    git(["checkout", "-q", "-b", "pp-ABC-2"], wt)
    with pytest.raises(CommitError, match="not pp-ABC-1"):
        getattr(WorktreeToolbox(worktree=wt, key=KEY, commit_style="key"), operation)("m")
    git(["checkout", "-q", "--detach"], wt)
    with pytest.raises(CommitError, match="no branch"):
        getattr(WorktreeToolbox(worktree=wt, key=KEY, commit_style="key"), operation)("m")


@pytest.mark.parametrize("operation", ["reword_commit", "squash_branch"])
def test_nothing_is_rewritten_during_a_merge_or_with_unresolved_conflicts(wt, operation):
    commit_file(wt, "b.txt", "1", f"{KEY}: one")
    (wt / "a.txt").write_text("mine\n")
    git(["commit", "-qam", f"{KEY}: mine"], wt)
    repo = wt.parent / "repo"
    git(["checkout", "-q", "main"], repo)
    (repo / "a.txt").write_text("theirs\n")
    git(["commit", "-qam", "theirs"], repo)
    git(["update-ref", "refs/remotes/origin/main", "main"], repo)
    import subprocess
    subprocess.run(["git", "merge", "origin/main"], cwd=wt, capture_output=True)
    with pytest.raises(CommitError, match="merge is in progress"):
        getattr(WorktreeToolbox(worktree=wt, key=KEY, commit_style="key"), operation)("m")


@pytest.mark.parametrize("operation", ["reword_commit", "squash_branch"])
def test_a_branch_with_no_commits_of_its_own_has_nothing_to_rewrite(wt, operation):
    with pytest.raises(CommitError, match="no commits of its own"):
        getattr(WorktreeToolbox(worktree=wt, key=KEY, commit_style="key"), operation)("m")


def test_a_run_with_no_worktree_is_refused():
    with pytest.raises(CommitError, match="no worktree"):
        BranchRewriter(None, KEY)


def test_main_is_never_touched(wt):
    main = git(["rev-parse", "main"], wt)
    commit_file(wt, "b.txt", "1", "one")
    toolbox = WorktreeToolbox(worktree=wt, key=KEY, commit_style="key")
    toolbox.reword_commit("x")
    toolbox.squash_branch("y")
    assert git(["rev-parse", "main"], wt) == main and git(["rev-parse", "origin/main"], wt) == main


# --- repairing a branch that already has a commit without the key (#29) -------------------------------------------------

def test_commits_without_the_key_are_repaired_on_a_local_branch_and_the_check_then_passes(wt):
    commit_file(wt, "b.txt", "1", "chore(deps): remove unused package")
    commit_file(wt, "c.txt", "2", f"{KEY}: already fine")
    commit_file(wt, "d.txt", "3", "another with no key\n\nand a body line")
    toolbox = WorktreeToolbox(worktree=wt, key=KEY, commit_style="key")
    assert toolbox.stray_commits()[0] is False
    assert toolbox.repair_commit_keys() == 2
    assert subjects(wt) == [f"{KEY}: another with no key", f"{KEY}: already fine", f"{KEY}: chore(deps): remove unused package"]
    assert "and a body line" in git(["log", "-1", "--format=%B"], wt)
    assert toolbox.stray_commits() == (True, []) and git(["status", "--porcelain"], wt) == ""
    assert git(["for-each-ref", "refs/original"], wt) == ""                             # no backup refs left behind
    assert toolbox.repair_commit_keys() == 0                                            # nothing left to do


def test_a_commit_that_names_another_ticket_is_not_renamed(wt):
    commit_file(wt, "b.txt", "1", "ABC-2: someone elses work")
    with pytest.raises(CommitError, match="belong to another ticket"):
        WorktreeToolbox(worktree=wt, key=KEY, commit_style="key").repair_commit_keys()
    assert subjects(wt) == ["ABC-2: someone elses work"]


def test_repair_will_not_rewrite_over_uncommitted_work(wt):
    commit_file(wt, "b.txt", "1", "no key")
    (wt / "b.txt").write_text("changed but not committed")
    with pytest.raises(CommitError, match="uncommitted changes"):
        WorktreeToolbox(worktree=wt, key=KEY, commit_style="key").repair_commit_keys()
    assert subjects(wt) == ["no key"]
