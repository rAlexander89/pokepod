import shlex
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from pokepod.adapters.persistence.sqlite import evals as store_mod
from pokepod.adapters.workspace.scratch import ScratchTrees
from pokepod.application.execution.eval_runs import EvalLab
from pokepod.domain.execution import evals
from pokepod.domain.execution.agent_run import RunResult


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "t@t")
    git(r, "config", "user.name", "t")
    (r / "greet.py").write_text("def greet():\n    return 'hi'\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "start")
    start = git(r, "rev-parse", "HEAD")
    (r / "greet.py").write_text("def greet():\n    return 'hello'\n")
    (r / "test_greet.py").write_text("from greet import greet\n\ndef test_it():\n    assert greet() == 'hello'\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "fix")
    return SimpleNamespace(path=r, start=start, fix=git(r, "rev-parse", "HEAD"))


class FakeAgent:
    """Edits greet.py the way the fix did, or does nothing, and reports tokens."""

    def __init__(self, fixes=True, timed_out=False):
        self.fixes, self.timed_out, self.requests = fixes, timed_out, []

    def run(self, request):
        self.requests.append(request)
        if self.fixes:
            (request.worktree / "greet.py").write_text("def greet():\n    return 'hello'\n")
        usage = SimpleNamespace(new_input=100, output=20, cache_write=5, cache_read=4000, model="claude-sonnet-5-5")
        return RunResult(0, self.timed_out, request.run_dir / "output.jsonl", None, usage)


def lab(repo, tmp_path, agent):
    conn = sqlite3.connect(":memory:")
    for statement in store_mod.SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
    clock = iter(range(1000, 2000, 7)).__next__
    return EvalLab(store=store_mod.SqliteEvals(conn), runner=agent, trees=ScratchTrees(repo.path, tmp_path / "scratch"),
                   role_prompt=lambda role: f"You are {role}.", runs_dir=tmp_path / "runs", db_path=str(tmp_path / "x.db"),
                   clock=lambda: float(clock()),
                   test_runner=lambda argv, tree: subprocess.run(argv, cwd=tree, capture_output=True).returncode == 0)


def add(lab_, repo):
    return lab_.add_case("test", title="Greet says hello", brief="greet() should return 'hello'", start=repo.start,
                         check="tests", test_cmd=f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider test_greet.py",
                         nature="bug_fix", hidden={"commit": repo.fix, "files": ["test_greet.py"]})


def test_a_run_that_makes_the_fix_passes_the_hidden_test_and_records_tokens(repo, tmp_path):
    agent = FakeAgent(fixes=True)
    lab_ = lab(repo, tmp_path, agent)
    case_id = add(lab_, repo)
    out = lab_.run(case_id, variant="base", model="claude-sonnet-5-5")
    assert out["passed"] is True and out["tokens"]["output"] == 20 and out["changed_roles"] == []
    assert "tests you cannot see" in agent.requests[0].prompt and "greet()" in agent.requests[0].prompt
    assert agent.requests[0].system_prompt.startswith("You are dev.")
    assert agent.requests[0].worktree != repo.path


def test_a_run_that_does_nothing_fails_and_leaves_the_repo_alone(repo, tmp_path):
    lab_ = lab(repo, tmp_path, FakeAgent(fixes=False))
    out = lab_.run(add(lab_, repo), variant="base")
    assert out["passed"] is False
    assert git(repo.path, "status", "--porcelain") == "" and git(repo.path, "worktree", "list").count("\n") == 0
    assert "return 'hello'" in (repo.path / "greet.py").read_text()  # the main checkout is untouched


def test_a_changed_prompt_is_used_and_recorded_as_changed_not_as_its_text(repo, tmp_path):
    agent = FakeAgent()
    lab_ = lab(repo, tmp_path, agent)
    out = lab_.run(add(lab_, repo), variant="terse", dev_prompt="Be terse.")
    assert agent.requests[0].system_prompt.startswith("Be terse.")
    assert out["changed_roles"] == ["dev"]
    assert "terse" not in str(evals.public([out], {1: "bug_fix"})).lower()


def test_a_timed_out_run_is_not_scored(repo, tmp_path):
    lab_ = lab(repo, tmp_path, FakeAgent(timed_out=True))
    assert lab_.run(add(lab_, repo), variant="base")["passed"] is None


def test_the_plan_says_what_earlier_runs_cost(repo, tmp_path):
    lab_ = lab(repo, tmp_path, FakeAgent())
    case_id = add(lab_, repo)
    assert lab_.plan([case_id], 3, "base") == {"runs": 3, "per_run": None, "total": None}
    lab_.run(case_id, variant="base")
    assert lab_.plan([case_id], 3, "base") == {"runs": 3, "per_run": 125, "total": 375}


def test_hidden_test_paths_cannot_leave_the_repo():
    with pytest.raises(evals.EvalError):
        evals.case("t", "b", "abc", "tests", "x", hidden={"commit": "c", "files": ["../etc/passwd"]})
    with pytest.raises(evals.EvalError):
        evals.case("t", "b", "abc", "tests", "x", hidden={"commit": "c", "files": ["/etc/passwd"]})


def test_dev_words_on_a_replay_are_kept_and_counted_not_shared(repo, tmp_path):
    class Says(FakeAgent):
        def run(self, request):
            out = super().run(request)
            return RunResult(0, False, out.output_path, {"result": "Done.\nOutcome: better_way - a one-line fix"}, out.usage)
    lab_ = lab(repo, tmp_path, Says())
    case_id = add(lab_, repo)
    out = lab_.run(case_id, variant="base")
    assert out["report"] == "better_way" and "Outcome:" in lab_._runner.requests[0].prompt
    row = evals.compare(lab_._store.results())[0]
    assert row["reports"] == {"followed": 0, "better_way": 1, "found_bug": 0, "disagreed": 0}
    assert "report" not in evals.public(lab_._store.results(), {case_id: "bug_fix"})["runs"][0]
