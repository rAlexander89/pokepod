"""A repo whose default branch is not called main works the same."""
import pytest

from pokepod.adapters.workspace.git import GitWorkspace, default_branch
from tests.builders import git, make_repo


def renamed(tmp_path, name):
    origin = make_repo(tmp_path / "origin")
    git(["branch", "-m", name], origin)
    git(["clone", "-q", str(origin), str(tmp_path / "clone")], tmp_path)
    return origin, tmp_path / "clone"


@pytest.mark.parametrize("name", ["main", "master", "develop"])
def test_a_ticket_starts_from_and_stays_current_with_the_repo_s_own_default(tmp_path, name):
    origin, repo = renamed(tmp_path, name)
    assert default_branch(repo) == name
    ws = GitWorkspace(repo, runs_dir=tmp_path / "runs")
    tree = ws.ensure_worktree("ABC-1")
    assert default_branch(tree) == name
    assert ws.bring_up_to_date("ABC-1") == []
    git(["commit", "-q", "--allow-empty", "-m", "ABC-1: work"], tree)
    assert ws.stray_commits("ABC-1") == (True, [])


def test_a_repo_with_no_remote_uses_the_branch_its_own_checkout_is_on(tmp_path):
    repo = make_repo(tmp_path / "repo")
    git(["branch", "-m", "trunk"], repo)
    assert default_branch(repo) == "trunk"
    tree = GitWorkspace(repo, runs_dir=tmp_path / "runs").ensure_worktree("ABC-1")
    assert default_branch(tree) == "trunk"
