"""When a pass gives a ticket to the PR agent: reviewers are waiting for an answer, or the pull request needs a draft."""

import pytest

from tests.fakes import MemoryAgentRuns, MemoryBoardQueries, MemoryBoardState, MemoryBoardUnitOfWork, MemoryPauseState
from pokepod.application.board.tickets import TicketCommands
from pokepod.application.delivery.pipeline import PipelineService
from pokepod.bootstrap import build_event_bus
from pokepod.domain.delivery import review
from pokepod.domain.execution.run_history import AgentRunRecord

ITEM = {"key": "inline:1", "kind": "inline", "author": "sam", "body": "rename this", "path": "a.py", "line": 4}
HEAD = "h" * 40


class Workspace:
    def branch_head(self, key):
        return HEAD


class Clock:
    now = 100

    def __call__(self):
        return float(self.now)


@pytest.fixture
def world():
    state, clock = MemoryBoardState(), Clock()
    commands = TicketCommands(lambda: MemoryBoardUnitOfWork(state), clock, build_event_bus())
    runs = MemoryAgentRuns()
    service = PipelineService(commands=commands, queries=MemoryBoardQueries(state), pause=MemoryPauseState(), runs=runs,
                              workspace=Workspace())
    return state, commands, runs, service, clock


def plan(service):
    return [(a.key, a.stage, a.role, a.skipped) for a in service.plan_pass()]


def waiting(commands, key="K-1", items=(ITEM,)):
    commands.record_note(key, "harness", "pr", "https://github.com/acme/app/pull/7")
    commands.record_note(key, "harness", review.ITEMS, review.encode(list(items)))


def test_a_dispatched_ticket_with_reviewers_waiting_goes_to_the_pr_agent_even_after_its_sprint_closed(world):
    state, commands, runs, service, clock = world
    state.add_ticket("K-1", "dispatched")      # no active sprint
    waiting(commands)
    assert plan(service) == [("K-1", "dispatched", "pr_agent", None)]


def test_a_dispatched_ticket_with_nobody_waiting_is_left_alone(world):
    state, commands, runs, service, clock = world
    state.add_ticket("K-1", "dispatched")
    commands.record_note("K-1", "harness", "pr", "https://github.com/acme/app/pull/7")
    assert plan(service) == []
    waiting(commands)
    commands.record_note("K-1", "pr_agent", review.HANDLED, review.with_handled(None, ["inline:1"]))
    assert plan(service) == []


def test_a_run_that_finished_and_changed_nothing_does_not_run_again_until_something_new_arrives(world):
    state, commands, runs, service, clock = world
    state.add_ticket("K-1", "dispatched")
    clock.now = 50
    waiting(commands)                               # the reviewers wrote before the run started
    runs.record(AgentRunRecord("K-1", "dispatched", "pr_agent", 100, 0, False, "o"))
    clock.now = 101
    assert plan(service) == []                      # it ran, left the item, and nothing has happened since
    clock.now = 200
    commands.add_comment("K-1", "harness", "1 new review comment(s) on the pull request")  # the harness saw more
    assert plan(service) == [("K-1", "dispatched", "pr_agent", None)]


def test_three_failed_runs_in_a_row_stop_the_pr_agent_for_a_person(world):
    state, commands, runs, service, clock = world
    state.add_ticket("K-1", "dispatched")
    waiting(commands)
    for t in (10, 20, 30):
        runs.record(AgentRunRecord("K-1", "dispatched", "pr_agent", t, 1, False, "o"))
    [(_, _, role, skipped)] = plan(service)
    assert role == "pr_agent" and "needs a human" in skipped


def test_a_flagged_ticket_is_not_given_to_the_pr_agent(world):
    state, commands, runs, service, clock = world
    state.add_ticket("K-1", "dispatched", flags=["needs-human"])
    waiting(commands)
    assert plan(service) == []


def test_a_ticket_ready_to_dispatch_gets_a_draft_once_for_each_commit(world):
    state, commands, runs, service, clock = world
    state.add_ticket("K-1", "ready_to_dispatch")
    assert plan(service) == [("K-1", "ready_to_dispatch", "pr_agent", None)]
    commands.record_note("K-1", "pr_agent", review.DRAFT, review.draft_note(HEAD, "K-1: t", "body"))
    assert plan(service) == []                       # drafted for this commit
    commands.record_note("K-1", "pr_agent", review.DRAFT, review.draft_note("other", "K-1: t", "body"))
    assert plan(service) == [("K-1", "ready_to_dispatch", "pr_agent", None)]  # the branch moved on


def test_a_ticket_that_already_has_a_pull_request_needs_no_draft(world):
    state, commands, runs, service, clock = world
    state.add_ticket("K-1", "ready_to_dispatch")
    commands.record_note("K-1", "harness", "pr", "https://github.com/acme/app/pull/7")
    assert plan(service) == []


def test_other_stages_are_unchanged_and_idle_says_what_a_dispatched_ticket_waits_for(world):
    state, commands, runs, service, clock = world
    state.add_ticket("K-1", "dispatched")
    state.add_ticket("K-2", "ready_for_qa")
    state.sprint_state["K-2"] = "active"
    assert plan(service) == [("K-2", "ready_for_qa", "qa", None)]
    assert "Waiting for reviewers" in service.idle_reason("K-1")["why"]
    waiting(commands)
    assert service.idle_reason("K-1") is None


def test_the_workflow_text_names_the_pr_agent_at_its_stages():
    from pokepod.application.delivery import workflow
    assert workflow.runners("dispatched") == ("pr_agent",) and workflow.runners("ready_to_dispatch") == ("pr_agent",)
    assert "pr_agent" in workflow.DUTIES and "pr_agent" in workflow.text()


def test_there_is_no_limit_on_review_rounds(world):
    """Twenty rounds of reviewers commenting, the pod reworking and the PR agent answering: the next comment still gets
    an answer, and the refinement a ticket returns to still starts with a clean count."""
    from pokepod.domain.execution import run_history
    state, commands, runs, service, clock = world
    state.add_ticket("K-1", "dispatched")
    commands.record_note("K-1", "harness", "pr", "https://github.com/acme/app/pull/7")
    for n in range(20):
        clock.now = 1000 * (n + 1)
        runs.record(AgentRunRecord("K-1", "in_refinement", "product", clock.now + 1, 0, False, "o"))
        runs.record(AgentRunRecord("K-1", "in_refinement", "staff", clock.now + 2, 0, False, "o"))
        runs.record(AgentRunRecord("K-1", "in_dev", "dev", clock.now + 3, 0, False, "o"))
        runs.record(AgentRunRecord("K-1", "dispatched", "pr_agent", clock.now + 4, 0, False, "o"))
        clock.now += 10
        commands.record_note("K-1", "harness", review.ITEMS, review.encode([{**ITEM, "key": f"inline:{n}"}]))
        commands.add_comment("K-1", "harness", "1 new review comment(s) on the pull request")
        assert plan(service) == [("K-1", "dispatched", "pr_agent", None)], n
    assert run_history.product_rounds(service._work_runs("K-1")) == 0  # the latest stay in refinement has had no round yet


# --- a pull request that ended: no agent works on the ticket ---------------------------------------------------------

def test_no_pass_gives_work_to_a_ticket_whose_pull_request_ended(world):
    state, commands, runs, service, clock = world
    for key, stage in (("K-1", "in_dev"), ("K-2", "ready_for_qa"), ("K-3", "dispatched"), ("K-4", "in_dev")):
        state.add_ticket(key, stage)
        state.sprint_state[key] = "active"
    waiting(commands, "K-3")
    commands.record_note("K-1", "harness", "pr", "https://github.com/acme/app/pull/1")
    commands.record_note("K-1", "harness", review.ENDED, "closed")
    commands.record_note("K-2", "harness", review.ENDED, "merged")
    commands.record_note("K-3", "harness", review.ENDED, "closed")
    assert [(k, r) for k, _, r, _ in plan(service)] == [("K-4", "dev")]
    del state.tickets["K-4"]            # the fake queries cannot read a live ticket's detail; the ended ones are skipped before that
    assert service.plan_triage(now=10**9) == []
    commands.record_note("K-1", "harness", review.ENDED, "open")   # reopened: it is a ticket like any other again
    assert ("K-1", "dev") in [(k, r) for k, _, r, _ in plan(service)]


def test_a_run_stopped_because_the_pull_request_ended_is_not_reported_as_a_failure(world):
    from types import SimpleNamespace
    from pokepod.application.harness.passes import PassService
    state, commands, runs, service, clock = world
    state.add_ticket("K-1", "in_dev")
    commands.record_note("K-1", "harness", review.ENDED, "merged")
    raised, logged = [], []
    agents = SimpleNamespace(run=lambda *a, **k: SimpleNamespace(run=SimpleNamespace(exit_code=-15, timed_out=False)))
    passes = PassService(pipeline=service, commands=commands, agents=agents,
                         settings=SimpleNamespace(claude_code_access=True, model="m", test_cmd="", app_cmd="", app_url="",
                                                  bot_domain="", bot_credentials="", commands_for=lambda role: (), command_timeout=600, frontend_globs=(), browser_threshold=0.01, browser_large_change=10.0),
                         log=SimpleNamespace(log=logged.append), notices=SimpleNamespace(raise_notice=lambda *a, **k: raised.append(a)))
    passes.run_agent("dev", "K-1")
    assert raised == [] and any("stopped because the pull request ended" in m for m in logged)
    commands.record_note("K-1", "harness", review.ENDED, "open")
    passes.run_agent("dev", "K-1")
    assert len(raised) == 1   # a real failure is still reported


def test_a_closed_ticket_card_says_why_it_stopped():
    from pokepod.entrypoints.web.viewmodels.pipeline import review_text

    class Commands:
        def last_note(self, key, kind): return {"pr": "https://h/p/1", review.ENDED: "closed"}.get(kind)

    assert review_text(Commands(), "K-1") == "pull request closed without merging: work stopped"


# --- a good run clears the error the same role raised on the same ticket ---------------------------------------------

def test_a_successful_run_acknowledges_the_earlier_could_not_start_notice_and_a_failed_one_does_not(world):
    from types import SimpleNamespace
    from pokepod.application.harness.passes import PassService
    state, commands, runs, service, clock = world
    state.add_ticket("K-1", "in_dev")
    cleared, raised = [], []
    outcomes = iter([SimpleNamespace(run=SimpleNamespace(exit_code=1, timed_out=False)),
                     SimpleNamespace(run=SimpleNamespace(exit_code=0, timed_out=False))])
    passes = PassService(pipeline=service, commands=commands, agents=SimpleNamespace(run=lambda *a, **k: next(outcomes)),
                         settings=SimpleNamespace(claude_code_access=True, model="m", test_cmd="", app_cmd="", app_url="",
                                                  bot_domain="", bot_credentials="", commands_for=lambda role: (), command_timeout=600, frontend_globs=(), browser_threshold=0.01, browser_large_change=10.0),
                         log=SimpleNamespace(log=lambda m: None),
                         notices=SimpleNamespace(raise_notice=lambda *a, **k: raised.append(a),
                                                 resolve_ticket_run=lambda source, ticket: cleared.append((source, ticket)) or 1))
    passes.run_agent("dev", "K-1")
    assert cleared == [] and len(raised) == 1          # it failed: nothing is cleared, a notice is raised
    passes.run_agent("dev", "K-1")
    assert cleared == [("dev run", "K-1")] and len(raised) == 1


def test_clearing_a_notice_can_never_fail_a_run(world):
    from types import SimpleNamespace
    from pokepod.application.harness.passes import PassService
    state, commands, runs, service, clock = world
    state.add_ticket("K-1", "in_dev")

    def boom(*a):
        raise OSError("database is locked")

    passes = PassService(pipeline=service, commands=commands,
                         agents=SimpleNamespace(run=lambda *a, **k: SimpleNamespace(run=SimpleNamespace(exit_code=0, timed_out=False))),
                         settings=SimpleNamespace(claude_code_access=True, model="m", test_cmd="", app_cmd="", app_url="",
                                                  bot_domain="", bot_credentials="", commands_for=lambda role: (), command_timeout=600, frontend_globs=(), browser_threshold=0.01, browser_large_change=10.0),
                         log=SimpleNamespace(log=lambda m: None),
                         notices=SimpleNamespace(raise_notice=lambda *a, **k: None, resolve_ticket_run=boom))
    assert passes.run_agent("dev", "K-1").run.exit_code == 0
