"""PokeRun approval against real git and SQLite: nothing runs until a person approves, and the run is what they approved."""

import pytest

from tests.application.test_cycle_automation import World
from tests.builders import git
from pokepod.application.delivery.integration import PokeRunBlocked
from pokepod.domain.delivery import pokerun
from pokepod.domain.shared.automation import AUTOPILOT


def world(tmp_path, approval=True, test_cmd="true", tickets=("ABC-1",)):
    return World(tmp_path, AUTOPILOT, tickets=tickets, pokerun_approval=approval, test_cmd=test_cmd)


def arrive(w, key="ABC-1", name=None):
    """A ticket with a commit, approved by all three reviewers, at QA approved."""
    def go(s):
        settings = w.container.settings()
        worktree = s.workspace(settings).ensure_worktree(key)
        (worktree / (name or f"{key}.txt")).write_text(f"{key}\n")
        git(["add", "-A"], worktree)
        git(["commit", "-q", "-m", f"{key}: work"], worktree)
        for role in ("pr_review", "perf_review", "qa"):
            s.tickets.record_approval(key, role, git(["rev-parse", "HEAD"], worktree))
        s.tickets.record_note(key, "user", "adopted", "test")
        s.tickets.move_stage(key, "qa_approved", "user", "works")
    w.do(go)


def service(w, fn):
    settings = w.container.settings()
    return w.do(lambda s: fn(s.integration(settings), settings.test_cmd))


def approve(w, key="ABC-1"):
    service(w, lambda svc, cmd: svc.approve(key, cmd, seen=pokerun.fingerprint(svc.plan(key, cmd)), confirm=True))


def edit(w, text, left_out=(), timeout="", key="ABC-1"):
    service(w, lambda svc, cmd: svc.edit(key, cmd, text=text, left_out=list(left_out), timeout=timeout))


def result(w, key="ABC-1"):
    return service(w, lambda svc, cmd: svc.result(key))


def review(w, key="ABC-1"):
    return service(w, lambda svc, cmd: svc.review(key, cmd))


def test_approval_is_off_by_default_and_the_loop_runs_it_as_before(tmp_path):
    from pokepod.domain.workspace.config import Config
    assert Config().agents.pokerun_approval is False
    w = world(tmp_path, approval=False)
    arrive(w)
    w.cycle()
    assert w.stage() == "ready_to_dispatch" and w.notes("pokerun_plan") and result(w)["ok"]


def test_with_approval_off_only_the_configured_command_runs_whatever_a_plan_note_holds(tmp_path):
    w = world(tmp_path)
    arrive(w)
    edit(w, "touch edited")
    w.container.set_pokerun_approval(False)
    w.cycle()
    assert [r["command"] for r in result(w)["runs"]] == ["true"]
    with pytest.raises(PokeRunBlocked, match="approval is on"):
        edit(w, "touch edited")


def test_nothing_runs_until_a_person_approves_and_the_plan_is_written_meanwhile(tmp_path):
    w = world(tmp_path)
    arrive(w)
    w.cycle(3)
    assert w.stage() == "qa_approved" and result(w) is None and review(w) == "needed"
    assert len(w.notes("pokerun_plan")) == 1 and not any("PokeRun" in x for x in w.tasks.started)
    assert service(w, lambda svc, cmd: svc.try_ticket("ABC-1", cmd)) is False and w.stage() == "qa_approved"
    approve(w)
    w.cycle()
    assert w.stage() == "ready_to_dispatch" and result(w)["ok"]


def test_approving_does_not_notify_you_of_the_plan_you_are_reading(tmp_path):
    w = world(tmp_path)
    arrive(w)
    approve(w)
    assert not [n for n in w.container.notices().open_notices() if n["source"] == "PokeRun"]


def test_the_edited_plan_is_what_runs_command_by_command(tmp_path):
    w = world(tmp_path)
    arrive(w)
    edit(w, "true\ntest -f ABC-1.txt\ntest -f nothing\ntouch never", timeout="30")
    approve(w)
    w.cycle()
    ran = result(w)
    assert [(r["command"], r["exit_code"]) for r in ran["runs"]] == [
        ("true", 0), ("test -f ABC-1.txt", 0), ("test -f nothing", 1)]
    assert not ran["ok"] and "`test -f nothing` exited 1 with ABC-1 on top of main alone" in ran["message"]
    assert ran["plan"]["checks"][1]["timeout"] == 30 and w.stage() == "qa_approved"


def test_a_failed_run_uses_up_the_approval(tmp_path):
    w = world(tmp_path, test_cmd="false")
    arrive(w)
    approve(w)
    w.cycle()
    w.do(lambda s: s.tickets.clear_flag("ABC-1", "needs-human", "user"))
    assert review(w) == "needed"


def test_a_ticket_passing_after_the_approval_makes_it_stale(tmp_path):
    w = world(tmp_path, tickets=("ABC-1", "ABC-2"))
    arrive(w, "ABC-1")
    arrive(w, "ABC-2")
    approve(w, "ABC-1")
    approve(w, "ABC-2")
    assert service(w, lambda svc, cmd: svc.try_ticket("ABC-1", cmd))
    assert review(w, "ABC-2") == "stale"
    assert service(w, lambda svc, cmd: svc.try_ticket("ABC-2", cmd)) is False and result(w, "ABC-2") is None


def test_a_new_commit_makes_the_approval_stale_and_an_old_page_cannot_approve(tmp_path):
    w = world(tmp_path)
    arrive(w)
    seen = service(w, lambda svc, cmd: pokerun.fingerprint(svc.plan("ABC-1", cmd)))
    approve(w)
    worktree = w.do(lambda s: s.workspace(w.container.settings()).ensure_worktree("ABC-1"))
    (worktree / "more.txt").write_text("more\n")
    git(["add", "-A"], worktree)
    git(["commit", "-q", "-m", "ABC-1: more"], worktree)
    assert review(w) == "stale"
    with pytest.raises(PokeRunBlocked, match="changed while you were reading"):
        service(w, lambda svc, cmd: svc.approve("ABC-1", cmd, seen=seen, confirm=True))


def test_a_ticket_left_out_of_the_plan_is_not_merged(tmp_path):
    w = world(tmp_path, test_cmd="true", tickets=("ABC-1", "ABC-2"))
    arrive(w, "ABC-1")
    approve(w, "ABC-1")
    w.cycle()
    arrive(w, "ABC-2")
    edit(w, "true\ntest ! -f ABC-1.txt", left_out=["ABC-1"], key="ABC-2")
    approve(w, "ABC-2")
    assert service(w, lambda svc, cmd: svc.try_ticket("ABC-2", cmd))
    assert result(w, "ABC-2")["plan"]["layered"] == []


def test_a_refused_command_saves_nothing(tmp_path):
    w = world(tmp_path)
    arrive(w)
    for text in ("git push origin main", "make test | tee x", "", "true\ncurl http://example.com"):
        with pytest.raises(PokeRunBlocked):
            edit(w, text)
    assert service(w, lambda svc, cmd: svc.plan("ABC-1", cmd))["checks"][0]["command"] == "true"


def test_a_collision_is_recorded_and_shown_without_running_a_command(tmp_path):
    w = world(tmp_path, tickets=("ABC-1", "ABC-2"))
    arrive(w, "ABC-1", name="shared.txt")
    arrive(w, "ABC-2", name="shared.txt")
    approve(w, "ABC-1")
    w.cycle()
    approve(w, "ABC-2")
    w.cycle()
    ran = result(w, "ABC-2")
    assert ran["runs"] == [] and ran["message"] == "PokeRun failed: ABC-2 collides with ABC-1 in shared.txt."


def test_a_command_past_its_time_limit_fails_the_run(tmp_path):
    w = world(tmp_path)
    arrive(w)
    edit(w, "sleep 20", timeout="1")
    approve(w)
    w.cycle()
    ran = result(w)
    assert ran["runs"][0]["timed_out"] and "ran past its time limit" in ran["message"]


def test_send_back_needs_a_reason_returns_it_to_qa_and_forgets_the_approval(tmp_path):
    w = world(tmp_path)
    arrive(w)
    approve(w)
    with pytest.raises(PokeRunBlocked, match="say why"):
        service(w, lambda svc, cmd: svc.send_back("ABC-1", "  "))
    service(w, lambda svc, cmd: svc.send_back("ABC-1", "check the empty case"))
    assert w.stage() == "ready_for_qa"
    detail = w.do(lambda s: s.queries.ticket_detail("ABC-1"))
    assert any("check the empty case" in c["body"] for c in detail["comments"])
    w.do(lambda s: s.tickets.move_stage("ABC-1", "qa_approved", "qa", "works"))
    assert review(w) == "needed"
