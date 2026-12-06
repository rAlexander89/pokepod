"""get_diff: a reviewer reads what the ticket's branch adds, and nothing else."""

import subprocess

from pokepod.adapters.runner.toolbox import WorktreeToolbox
from pokepod.application.execution.gateway import RunTools


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args], cwd=cwd, check=True,
                   capture_output=True)


def tools(repo):
    return RunTools(role="pr_review", key="K-1", commands=None, queries=None,
                    toolbox=WorktreeToolbox(worktree=repo, key="K-1"), app=None)


def branched_repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "old.txt").write_text("old\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "start")
    git(tmp_path, "switch", "-qc", "pp-K-1")
    return tmp_path


def test_the_diff_holds_only_the_branchs_changes(tmp_path):
    repo = branched_repo(tmp_path)
    (repo / "new.txt").write_text("search\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "K-1: add search")
    result = tools(repo).get_diff()
    assert "+search" in result["diff"] and "old.txt" not in result["diff"]
    assert "new.txt" in result["files"] and result["next_offset"] is None
    assert tools(repo).get_diff(path="old.txt")["diff"] == ""


def test_a_long_diff_is_read_in_pieces_that_join_up(tmp_path):
    repo = branched_repo(tmp_path)
    (repo / "big.txt").write_text("".join(f"line {n}\n" for n in range(9000)))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "K-1: add data")
    reader = tools(repo)
    pieces, offset = [], 0
    while offset is not None:
        result = reader.get_diff(offset=offset)
        assert len(result["diff"]) <= RunTools.MAX_DIFF_CHARS
        pieces.append(result["diff"])
        offset = result["next_offset"]
    assert len(pieces) > 1 and "".join(pieces).count("\n+line ") == 9000
