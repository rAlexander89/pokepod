"""Paired runs: one task down two paths, with a fake runner and a real throwaway repo. No model runs."""

import json
import shlex
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from pokepod.adapters.persistence.sqlite import paired as store_mod
from pokepod.adapters.workspace.scratch import ScratchTrees, apply_patch
from pokepod.application.execution.paired_runs import LAB_TOOLS, PairedGate, PairedLab
from pokepod.application.harness.inflight import InFlight
from pokepod.domain.execution import paired
from pokepod.domain.execution.agent_run import RunResult
from pokepod.domain.shared.concurrency import Limits

SECRET = "sk-ant-api03-SENTINELSECRETVALUE1234567890"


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
    (r / ".env.local").write_text(f"API_KEY={SECRET}\n")
    (r / ".gitignore").write_text(".env.local\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "start")
    return SimpleNamespace(path=r, start=git(r, "rev-parse", "HEAD"))


class Agents:
    """Stands in for Claude Code. It knows each role by its request, edits like a person would, and keeps count of how many
    are live at once, in all and per arm."""

    def __init__(self, delay=0.0, tokens=100, inflight=None, timed_out_roles=()):
        self.requests, self.lock, self.live, self.peak = [], threading.Lock(), {"harness": 0, "naked": 0}, {"harness": 0, "naked": 0, "total": 0}
        self.delay, self.tokens, self.inflight, self.timed_out_roles = delay, tokens, inflight, timed_out_roles
        self.max_in_flight, self.tree_arm = 0, {}

    def run(self, request):
        arm = "naked" if request.role == "naked" else "harness"
        if request.role == "judge":  # the judge belongs to the arm whose checkout it reads
            arm = self.tree_arm.get(str(request.worktree), "harness")
        else:
            self.tree_arm[str(request.worktree)] = arm
        with self.lock:
            self.requests.append(request)
            self.live[arm] += 1
            self.peak[arm] = max(self.peak[arm], self.live[arm])
            self.peak["total"] = max(self.peak["total"], sum(self.live.values()))
            if self.inflight is not None:
                self.max_in_flight = max(self.max_in_flight, len(self.inflight.running()))
        try:
            time.sleep(self.delay)
            head = git(request.worktree, "rev-parse", "HEAD")
            final = "Done."
            if request.role == "staff":
                final = "Plan: change greet() to say hello."
            elif request.role in ("dev", "naked"):
                (request.worktree / "greet.py").write_text("def greet():\n    return 'hello'\n")
                (request.worktree / "test_greet.py").write_text("from greet import greet\n\ndef test_it():\n    assert greet() == 'hello'\n")
                final = f"Changed greet.\nOutcome: followed - as planned\nkey {SECRET}\nhead {head}"
            elif request.role == "judge":
                final = "Looks right.\nVerdict: pass - greet says hello"
            usage = SimpleNamespace(new_input=self.tokens, output=20, cache_write=5, cache_read=4000, model="m")
            request.run_dir.mkdir(parents=True, exist_ok=True)
            out = request.run_dir / "output.jsonl"
            out.write_text(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use"}]}}) + "\n"
                           + json.dumps({"type": "result", "num_turns": 3, "total_cost_usd": 0.05}) + "\n")
            timed = request.role in self.timed_out_roles
            return RunResult(None if timed else 0, timed, out, {"type": "result", "result": final}, usage)
        finally:
            with self.lock:
                self.live[arm] -= 1


def lab_for(repo, tmp_path, agents, *, enabled=True, per_week=3, limits=None, inflight=None, draws=(0.1, 0.1)):
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    for statement in store_mod.SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
    store = store_mod.SqlitePaired(conn)
    draw = iter(draws).__next__
    inflight = inflight or InFlight()
    limits = limits or Limits(total=2, tests_safe=True)

    def slot(role, key):
        run, why = inflight.begin(role, key, limits, 0.0)
        return ((lambda: inflight.end(run)), "") if run else (None, why)

    trees = ScratchTrees(repo.path, tmp_path / "scratch")
    agents.inflight = inflight
    def tick():  # real time, so a wait for a place under the limit takes as long as it would
        return 1_000_000.0 + time.monotonic()

    lab = PairedLab(store=store, runner=agents, trees=trees, role_prompt=lambda role: f"You are {role}.",
                    tool_grants=lambda role: None, runs_dir=tmp_path / "runs", db_path=str(tmp_path / "x.db"), clock=tick, draw=draw,
                    slot=slot, sleep=lambda s: time.sleep(0.005), enabled=lambda: enabled, per_week=lambda: per_week,
                    access=True, wait_limit=20.0,
                    test_runner=lambda argv, tree: subprocess.run(argv, cwd=tree, capture_output=True).returncode == 0)
    return lab, store, inflight


def make(lab, repo, **kw):
    return lab.create(source="case", ref="1", title="Greet says hello", brief="greet() in greet.py should return 'hello'",
                      start=repo.start, nature="bug_fix", app="link",
                      test_cmd=f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider test_greet.py", **kw)


# --- two checkouts, one commit --------------------------------------------------------------------------------------------------

def test_both_arms_start_from_the_same_commit_in_checkouts_of_their_own(repo, tmp_path):
    agents = Agents()
    lab, store, _ = lab_for(repo, tmp_path, agents)
    pair = lab.run(make(lab, repo))
    trees = {r.role: r.worktree for r in agents.requests if r.role in ("dev", "naked")}
    assert trees["dev"] != trees["naked"] and repo.path not in (trees["dev"], trees["naked"])
    assert pair["start"] == repo.start
    saw = {line.split("head ")[1] for a in pair["arms"].values() for line in a["summary"].splitlines() if line.startswith("head ")}
    assert saw == {repo.start}  # each arm's dev saw the same starting commit as HEAD
    assert pair["status"] == "done" and set(pair["arms"]) == {"harness", "naked"}
    assert not any(Path(r.worktree).exists() for r in agents.requests)  # the throwaway checkouts are gone
    assert (repo.path / "greet.py").read_text() == "def greet():\n    return 'hi'\n"  # the main checkout never changed
    assert git(repo.path, "status", "--short") == ""


def test_the_naked_arm_is_given_the_task_text_and_nothing_of_pokepods(repo, tmp_path):
    agents = Agents()
    lab, _, _ = lab_for(repo, tmp_path, agents)
    lab.run(make(lab, repo))
    naked = next(r for r in agents.requests if r.role == "naked")
    assert naked.prompt == "Greet says hello\n\ngreet() in greet.py should return 'hello'\n"
    assert naked.system_prompt == "" and naked.tools == ()
    assert set(json.loads(naked.gateway_env["POKEPOD_ALLOW_BASH"])) == {
        f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider test_greet.py"}
    assert set(naked.gateway_env) == {"POKEPOD_ALLOW_BASH"}  # no ticket, no database, no scope of ours
    everything = naked.prompt + naked.system_prompt
    for word in ("You are", "Plan", "Outcome", "harness", "Pokepod", "staff", "evaluation"):
        assert word not in everything
    dev = next(r for r in agents.requests if r.role == "dev")
    assert dev.system_prompt.startswith("You are dev.") and "Plan: change greet()" in dev.prompt  # the harness arm has all of that


def test_no_agent_of_either_arm_can_push_comment_or_move_a_ticket(repo, tmp_path):
    agents = Agents()
    lab, _, _ = lab_for(repo, tmp_path, agents)
    lab.run(make(lab, repo))
    forbidden = {"commit", "post_comment", "move_ticket", "flag_ticket", "approve_ticket", "run_command", "squash_branch",
                 "request_changes", "draft_pull_request", "bot_login"}
    for r in agents.requests:
        assert set(r.tools) <= set(LAB_TOOLS) and not forbidden & set(r.tools), r.role
        if r.role in ("staff", "dev"):
            assert r.tools  # never empty: an empty grant would mean the role's whole profile
            assert r.gateway_env["POKEPOD_DB"] == str(tmp_path / "x.db")  # a scratch database, not the board's
    assert git(repo.path, "branch", "--list") .strip() == "* main"  # nothing was pushed or branched


def test_a_role_the_person_took_a_tool_from_does_not_get_it_back(repo, tmp_path):
    agents = Agents()
    lab, _, _ = lab_for(repo, tmp_path, agents)
    lab._tool_grants = lambda role: ("git_log",) if role == "dev" else None
    lab.run(make(lab, repo))
    assert next(r for r in agents.requests if r.role == "dev").tools == ("git_log",)
    lab2, _, _ = lab_for(repo, tmp_path, Agents())
    lab2._tool_grants = lambda role: ("commit",)  # nothing a lab may have: the minimum, not everything
    lab2.run(make(lab2, repo))
    assert all(r.tools == ("git_log",) for r in lab2._runner.requests if r.role == "dev")


# --- measured the same way -----------------------------------------------------------------------------------------------------

def test_identical_work_is_measured_identically_and_both_are_judged_the_same_way(repo, tmp_path):
    agents = Agents()
    lab, _, _ = lab_for(repo, tmp_path, agents)
    pair = lab.run(make(lab, repo))
    h, n = pair["arms"]["harness"]["metrics"], pair["arms"]["naked"]["metrics"]
    for key in ("files_changed", "lines_added", "lines_removed", "new_tests", "tests_passed", "judge", "outside_area", "render_ok"):
        assert h[key] == n[key], key
    assert (h["tests_passed"], h["judge"], h["files_changed"], h["new_tests"]) == (True, "pass", 2, 1)
    assert h["roles"] == ["staff", "dev"] and n["roles"] == ["naked"] and h["agent_runs"] == 2 and n["agent_runs"] == 1
    assert h["tokens"]["output"] == 40 and n["tokens"]["output"] == 20 and h["turns"] == 6 and n["turns"] == 3
    assert h["report"] == "followed" and h["cost_usd"] == 0.1 and n["cost_usd"] == 0.05
    judges = [r for r in agents.requests if r.role == "judge"]
    assert len(judges) == 2 and judges[0].system_prompt == judges[1].system_prompt
    assert judges[0].tools == () and judges[0].gateway_env == {}
    for j in judges:
        assert "tests: passed" in j.prompt and "greet.py" in j.prompt
        assert "harness" not in j.prompt.lower() and "naked" not in j.prompt.lower() and "staff" not in j.prompt.lower()
    assert judges[0].prompt.split("head ")[0] == judges[1].prompt.split("head ")[0]  # the same prompt up to the commit id


def test_the_judge_and_the_checks_do_not_count_in_what_an_arm_cost(repo, tmp_path):
    agents = Agents(tokens=1000)
    lab, _, _ = lab_for(repo, tmp_path, agents)
    pair = lab.run(make(lab, repo))
    assert pair["arms"]["naked"]["metrics"]["tokens"]["new_input"] == 1000  # one agent; the judge's 1000 are not in it
    assert pair["arms"]["harness"]["metrics"]["tokens"]["new_input"] == 2000


def test_secrets_never_reach_the_stored_numbers_summaries_or_an_export(repo, tmp_path):
    agents = Agents()
    lab, store, _ = lab_for(repo, tmp_path, agents)
    pair = lab.run(make(lab, repo))
    for arm in pair["arms"].values():
        assert SECRET not in arm["summary"] and "[redacted]" in arm["summary"]
        assert SECRET not in json.dumps(arm["metrics"]) and SECRET not in Path(arm["patch_path"]).read_text()
    assert SECRET not in json.dumps(paired.export(store.all()))
    assert all(".env.local" not in r.prompt for r in agents.requests)  # the ignored env file was never in either checkout


# --- budgets and failures ------------------------------------------------------------------------------------------------------

def test_a_token_cap_stops_the_harness_arm_before_dev_and_is_recorded(repo, tmp_path):
    agents = Agents(tokens=1000)
    lab, _, _ = lab_for(repo, tmp_path, agents)
    pair = lab.run(make(lab, repo, token_cap=500))
    assert [r.role for r in agents.requests if r.role in ("staff", "dev")] == ["staff"]
    h, n = pair["arms"]["harness"]["metrics"], pair["arms"]["naked"]["metrics"]
    assert h["capped"] is True and h["gave_up"] is True and n["capped"] is True  # the naked one ran, and was over, too


def test_a_timeout_is_recorded_as_giving_up_and_the_other_arm_still_finishes(repo, tmp_path):
    agents = Agents(timed_out_roles=("naked",))
    lab, _, _ = lab_for(repo, tmp_path, agents)
    pair = lab.run(make(lab, repo))
    assert pair["arms"]["naked"]["metrics"]["timed_out"] is True and pair["arms"]["naked"]["metrics"]["gave_up"] is True
    assert pair["arms"]["harness"]["metrics"]["tests_passed"] is True and pair["status"] == "done"


def test_one_arm_failing_leaves_the_other_and_says_why(repo, tmp_path):
    class Boom(Agents):
        def run(self, request):
            if request.role == "naked":
                raise RuntimeError(f"claude is not signed in {SECRET}")
            return super().run(request)

    lab, _, _ = lab_for(repo, tmp_path, Boom())
    pair = lab.run(make(lab, repo))
    assert pair["arms"]["naked"]["status"] == "failed" and SECRET not in pair["arms"]["naked"]["error"]
    assert "not signed in" in pair["arms"]["naked"]["error"] and pair["arms"]["harness"]["status"] == "done"
    assert pair["status"] == "done" and "naked arm failed" in pair["note"]


# --- the cap on live agents ----------------------------------------------------------------------------------------------------

def test_side_by_side_the_two_arms_reach_two_live_agents_and_never_more(repo, tmp_path):
    agents = Agents(delay=0.08)
    lab, _, inflight = lab_for(repo, tmp_path, agents)
    pair = lab.run(make(lab, repo), parallel=True)
    assert agents.peak["harness"] == 1 and agents.peak["naked"] == 1 and agents.peak["total"] == 2
    assert pair["peak_live"] == {"harness": 1, "naked": 1, "total": 2}
    assert inflight.running() == []  # every place under the global limit was given back


def test_taking_turns_there_is_never_more_than_one_live_agent(repo, tmp_path):
    agents = Agents(delay=0.01)
    lab, _, _ = lab_for(repo, tmp_path, agents)
    pair = lab.run(make(lab, repo))
    assert agents.peak["total"] == 1 and pair["peak_live"]["total"] == 1


def test_the_harness_roles_never_overlap(repo, tmp_path):
    agents = Agents(delay=0.03)
    lab, _, _ = lab_for(repo, tmp_path, agents)
    lab.run(make(lab, repo), parallel=True)
    assert agents.peak["harness"] == 1  # staff, dev and the judge took turns


def test_a_second_agent_of_one_arm_is_refused_and_so_is_a_third_in_all():
    gate = PairedGate(1, slot=lambda role, key: ((lambda: None), ""), sleep=lambda s: None, clock=lambda: 0.0)
    with gate.agent("harness", "staff"):
        with pytest.raises(paired.LimitReached):
            with gate.agent("harness", "dev"):
                pass
        with gate.agent("naked", "naked"):
            assert gate.peak == {"harness": 1, "naked": 1, "total": 2}
            with pytest.raises(paired.LimitReached):
                with gate.agent("naked", "judge"):
                    pass
    assert gate.live == {"harness": 0, "naked": 0}


def test_a_refused_agent_leaves_nothing_reserved():
    taken = []
    gate = PairedGate(1, slot=lambda role, key: (taken.append(key) or (lambda: taken.remove(key)), ""), sleep=lambda s: None,
                      clock=lambda: 0.0)
    with gate.agent("harness", "staff"):
        with pytest.raises(paired.LimitReached):
            with gate.agent("harness", "dev"):
                pass
    assert taken == [] and gate.live == {"harness": 0, "naked": 0}
    with gate.agent("harness", "dev"):  # and the arm can go on
        pass


# --- sharing the global limit with other tickets ------------------------------------------------------------------------------

def test_with_a_global_limit_of_one_the_arms_take_turns_even_when_asked_to_run_together(repo, tmp_path):
    agents = Agents(delay=0.15)  # long enough that the recorded wait, rounded to a tenth of a second, is never 0.0
    lab, _, inflight = lab_for(repo, tmp_path, agents, limits=Limits(total=1, tests_safe=True))
    pair = lab.run(make(lab, repo), parallel=True)
    assert agents.peak["total"] == 1 and agents.max_in_flight == 1 and pair["status"] == "done"
    assert pair["arms"]["harness"]["metrics"]["waited_seconds"] + pair["arms"]["naked"]["metrics"]["waited_seconds"] > 0


def test_another_tickets_agents_cannot_go_over_the_global_limit_while_paired_agents_are_live(repo, tmp_path):
    inflight = InFlight()
    limits = Limits(total=2, tests_safe=True)
    inflight.begin("dev", "OTHER-1", limits, 0.0)  # one ticket's agent already holds a place
    agents = Agents(delay=0.03)
    lab, _, _ = lab_for(repo, tmp_path, agents, limits=limits, inflight=inflight)
    lab.run(make(lab, repo), parallel=True)
    assert agents.max_in_flight <= 2 and agents.peak["total"] == 1  # one place left for the pair: the arms took turns
    assert [r.key for r in inflight.running()] == ["OTHER-1"]


def test_a_paired_agent_that_never_gets_a_place_fails_its_arm_rather_than_exceeding_the_limit(repo, tmp_path):
    inflight = InFlight()
    limits = Limits(total=1, tests_safe=True)
    inflight.begin("dev", "OTHER-1", limits, 0.0)
    agents = Agents()
    lab, _, _ = lab_for(repo, tmp_path, agents, limits=limits, inflight=inflight)
    lab._wait_limit = 0.05
    pair = lab.run(make(lab, repo))
    assert pair["status"] == "failed" and agents.requests == []
    assert all("no place under the limit" in a["error"] for a in pair["arms"].values())


# --- making, blinding, judging, adopting -----------------------------------------------------------------------------------

def test_the_order_and_labels_are_drawn_and_recorded(repo, tmp_path):
    lab, store, _ = lab_for(repo, tmp_path, Agents(), draws=(0.9, 0.9))
    pair = store.get(make(lab, repo))
    assert pair["order"] == ["naked", "harness"] and pair["labels"] == {"A": "naked", "B": "harness"}


def test_paired_runs_are_off_until_turned_on_and_the_weekly_cap_holds(repo, tmp_path):
    off, _, _ = lab_for(repo, tmp_path, Agents(), enabled=False)
    with pytest.raises(paired.PairedError, match="off"):
        make(off, repo)
    lab, _, _ = lab_for(repo, tmp_path, Agents(), per_week=2, draws=(0.1,) * 6)
    make(lab, repo)
    make(lab, repo)
    with pytest.raises(paired.PairedError, match="weekly cap"):
        make(lab, repo)
    fresh, _, _ = lab_for(repo, tmp_path, Agents())
    with pytest.raises(paired.PairedError, match="not a commit"):
        fresh.create(source="case", ref="1", title="t", brief="b", start="nope")
    with pytest.raises(paired.PairedError, match="title"):
        fresh.create(source="case", ref="1", title=" ", brief="b", start="main")


def test_the_blind_verdict_names_the_arm_only_when_it_is_given(repo, tmp_path):
    lab, store, _ = lab_for(repo, tmp_path, Agents(), draws=(0.1, 0.9))  # B is the harness
    pid = make(lab, repo)
    with pytest.raises(paired.PairedError, match="finished"):
        lab.give_verdict(pid, "A")  # nothing to judge yet
    lab.run(pid)
    assert store.get(pid)["verdict"] == ""
    with pytest.raises(paired.PairedError):
        lab.give_verdict(pid, "C")
    done = lab.give_verdict(pid, "b", "it explained itself")
    assert done["verdict"] == "harness" and done["verdict_reason"] == "it explained itself" and done["verdict_at"]
    with pytest.raises(paired.PairedError, match="already"):
        lab.give_verdict(pid, "A")


def test_adopting_an_arm_puts_its_change_on_the_tickets_branch_and_keeps_the_other(repo, tmp_path):
    lab, store, _ = lab_for(repo, tmp_path, Agents())
    pid = make(lab, repo)
    lab.run(pid)
    git(repo.path, "branch", "PROJ-1")
    tree = tmp_path / "ticket-tree"
    git(repo.path, "worktree", "add", "-q", str(tree), "PROJ-1")
    done = lab.adopt(pid, "harness", "PROJ-1", lambda key: tree, apply_patch)
    assert done["adopted_arm"] == "harness" and done["adopted_key"] == "PROJ-1"
    assert (tree / "greet.py").read_text().endswith("'hello'\n")
    assert "from paired run" in git(tree, "log", "-1", "--format=%s")
    assert git(repo.path, "status", "--short") == ""  # the main checkout is untouched
    assert Path(done["arms"]["naked"]["patch_path"]).is_file()  # the other arm's change is kept
    with pytest.raises(paired.PairedError, match="already adopted"):
        lab.adopt(pid, "naked", "PROJ-1", lambda key: tree, apply_patch)


def test_a_change_that_no_longer_applies_is_refused_and_nothing_is_adopted(repo, tmp_path):
    lab, store, _ = lab_for(repo, tmp_path, Agents())
    pid = make(lab, repo)
    lab.run(pid)
    git(repo.path, "branch", "PROJ-2")
    tree = tmp_path / "ticket-tree2"
    git(repo.path, "worktree", "add", "-q", str(tree), "PROJ-2")
    (tree / "greet.py").write_text("def greet():\n    return 'yo'\n")
    git(tree, "commit", "-qam", "diverged")
    with pytest.raises(RuntimeError, match="does not apply"):
        lab.adopt(pid, "naked", "PROJ-2", lambda key: tree, apply_patch)
    assert store.get(pid)["adopted_arm"] == ""


def test_a_run_can_start_from_a_branch_name_and_records_the_commit(repo, tmp_path):
    lab, store, _ = lab_for(repo, tmp_path, Agents())
    pid = lab.create(source="ticket", ref="PROJ-9", title="t", brief="b", start="main")
    assert store.get(pid)["start"] == repo.start
