"""Several agent runs at once, over real SQLite and real git. The `claude` process is a fake that can wait for its sibling."""
import subprocess
import threading
from pathlib import Path

import pytest

from pokepod.application.harness.inflight import RUNS
from pokepod.bootstrap import Overrides
from tests.builders import insert_ticket, ticket_row
from tests.integration import test_pipeline_end_to_end as e2e


class Meeting:
    """The fake claude process: each run says which ticket it is on and waits for the others to be there too."""

    def __init__(self, parties, fail_on=()):
        self.parties = parties
        self.barrier = threading.Barrier(parties, timeout=10) if parties > 1 else None
        self.fail_on, self.seen, self.overlap = set(fail_on), [], 0
        self._lock, self._now = threading.Lock(), 0

    def __call__(self, argv, cwd, timeout):
        key = Path(cwd).name
        with self._lock:
            self.seen.append(key)
            self._now += 1
            self.overlap = max(self.overlap, self._now)
        try:
            if self.barrier is not None and len(self.seen) <= self.parties:  # only the first runs meet
                self.barrier.wait()  # raises when the sibling never starts: the runs were not in parallel
            if key in self.fail_on:
                raise RuntimeError(f"{key} blew up")
            return subprocess.CompletedProcess(argv, 0, stdout='{"type":"result"}\n', stderr="")
        finally:
            with self._lock:
                self._now -= 1


@pytest.fixture(autouse=True)
def nothing_in_flight():
    assert RUNS.running() == []
    yield
    assert RUNS.running() == []


def dev_actions(actions):
    return [a for a in actions if a["role"] == "dev"]


def build(tmp_path, repo, conn, meeting, **config):
    from tests.builders import make_container
    from pokepod.adapters.contracts.agents import PluginAgentRunner
    from pokepod_claude_code import ClaudeCodeRunner
    import sys
    runner = PluginAgentRunner(
        ClaudeCodeRunner(gateway_command=[sys.executable, "-m", "pokepod.entrypoints.gateway"], claude_bin="/bin/echo",
                         runner=meeting), not_enabled="Claude Code runs are not enabled on this machine")
    world = e2e.World.__new__(e2e.World)
    from tests.builders import PROJECT_WITH_MERGED, payload, sync, ticket
    sync(conn, payload(projects=[PROJECT_WITH_MERGED], tickets=[ticket("ABC-1", status="Ready for dev")]))
    insert_ticket(conn, "ABC-2", "ready_for_dev")
    from pokepod.bootstrap import Session
    world.conn, world.repo, world.tmp_path, world.calls = conn, repo, tmp_path, []
    world.container = make_container(tmp_path, repo=repo, overrides=Overrides(agent_runner=runner), **config)
    world.settings = world.container.settings()
    world.session = Session(world.container, conn)
    world.tickets = world.session.tickets
    return world


def test_two_dev_tickets_run_at_once_each_in_its_own_worktree(tmp_path, repo, conn):
    meeting = Meeting(parties=2)
    world = build(tmp_path, repo, conn, meeting, test_cmd="", max_concurrent_runs=3, max_concurrent={"dev": 2})
    actions = dev_actions(world.passes().plan(dry_run=False))
    assert [(a["key"], a["skipped"], a["exit_code"]) for a in actions] == [("ABC-1", None, 0), ("ABC-2", None, 0)]
    assert sorted(set(meeting.seen)) == ["ABC-1", "ABC-2"] and meeting.overlap == 2  # both were inside the process together
    for key in ("ABC-1", "ABC-2"):
        assert (tmp_path / "runs" / "worktrees" / key).is_dir()
        assert ticket_row(conn, key)["stage"] == "in_dev"
        assert world.session.agent_runs.runs_for(key)[0].exit_code == 0  # each records its own outcome


def test_a_failing_run_does_not_stop_its_sibling(tmp_path, repo, conn):
    meeting = Meeting(parties=2, fail_on={"ABC-1"})
    world = build(tmp_path, repo, conn, meeting, test_cmd="", max_concurrent_runs=3, max_concurrent={"dev": 2})
    actions = {a["key"]: a for a in dev_actions(world.passes().plan(dry_run=False))}
    assert actions["ABC-2"]["exit_code"] == 0
    assert actions["ABC-1"]["exit_code"] != 0  # its own outcome: it failed
    assert world.session.agent_runs.runs_for("ABC-2")[0].exit_code == 0


def test_with_the_defaults_the_second_dev_waits_and_nothing_overlaps(tmp_path, repo, conn):
    meeting = Meeting(parties=1)
    world = build(tmp_path, repo, conn, meeting)
    actions = dev_actions(world.passes().plan(dry_run=False))
    assert [(a["key"], a["skipped"]) for a in actions] == [("ABC-1", None), ("ABC-2", "dev is busy with ABC-1")]
    assert meeting.seen == ["ABC-1"] and meeting.overlap == 1


def test_a_third_dev_ticket_waits_with_a_message_naming_the_limit(tmp_path, repo, conn):
    meeting = Meeting(parties=2)
    world = build(tmp_path, repo, conn, meeting, test_cmd="", max_concurrent_runs=3, max_concurrent={"dev": 2})
    insert_ticket(conn, "ABC-3", "ready_for_dev")
    plan = {a["key"]: a["skipped"] for a in world.passes().plan(dry_run=True)}
    assert plan["ABC-1"] is None and plan["ABC-2"] is None
    assert "2 of 2 dev runs" in plan["ABC-3"] and "agents.max_concurrent.dev" in plan["ABC-3"]


def test_with_a_test_command_and_the_switch_off_two_dev_runs_do_not_start_together(tmp_path, repo, conn):
    meeting = Meeting(parties=1)
    world = build(tmp_path, repo, conn, meeting, test_cmd="make test", max_concurrent_runs=3, max_concurrent={"dev": 2})
    plan = {a["key"]: a["skipped"] for a in world.passes().plan(dry_run=True)}
    assert plan["ABC-1"] is None and "not marked safe to run in parallel" in plan["ABC-2"]


def test_allowed_agent_commands_count_as_something_to_collide_on(tmp_path, repo, conn):
    world = build(tmp_path, repo, conn, Meeting(parties=1), test_cmd="", max_concurrent_runs=3,
                  max_concurrent={"dev": 2}, commands={"dev": [{"pattern": "make test", "network": False}]})
    plan = {a["key"]: a["skipped"] for a in world.passes().plan(dry_run=True)}
    assert plan["ABC-1"] is None and "not marked safe to run in parallel" in plan["ABC-2"]


def test_the_switch_on_lets_them_overlap(tmp_path, repo, conn):
    meeting = Meeting(parties=2)
    world = build(tmp_path, repo, conn, meeting, test_cmd="make test", max_concurrent_runs=3,
                  max_concurrent={"dev": 2}, parallel_safe_repos=["app"])
    actions = dev_actions(world.passes().plan(dry_run=False))
    assert [a["exit_code"] for a in actions] == [0, 0] and meeting.overlap == 2


def test_a_run_over_the_limit_is_refused_even_when_two_callers_race(tmp_path, repo, conn):
    meeting = Meeting(parties=1)
    world = build(tmp_path, repo, conn, meeting)
    held, _ = RUNS.begin("dev", "ABC-9", world.settings.limits)
    try:
        res = world.passes().run_agent("dev", "ABC-1")
        assert res.run is None and meeting.seen == []
    finally:
        RUNS.end(held)


def test_a_changed_limit_is_used_by_the_next_pass_without_a_restart(tmp_path, repo, conn):
    meeting = Meeting(parties=1)
    world = build(tmp_path, repo, conn, meeting, test_cmd="")
    assert world.container.settings().limits.total == 1
    assert world.container.set_concurrency(3, {"dev": 5}) == ["the dev limit 5 is above the total 3: using 3"]
    limits = world.container.settings().limits
    assert (limits.total, limits.limit_for("dev")) == (3, 3)
