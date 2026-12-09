"""The loop under each automation setting, over real SQLite and git. The agents are fakes that do what their role would."""
import itertools

import pytest

from tests.builders import PROJECT_WITH_MERGED, git, make_container, make_repo, payload, set_stage, sync, ticket
from pokepod.bootstrap import Overrides
from pokepod.domain.execution.agent_run import RunResult
from pokepod.domain.shared.automation import AUTOPILOT, SWITCHABLE


class Agents:
    """Stands in for every agent: dev commits, the reviewers and QA approve and move the ticket on."""

    def __init__(self):
        self.ran: list[tuple[str, str]] = []
        self.fail = False
        self.during = lambda role: None
        self.container = None

    def run(self, request):
        key, role = request.worktree.name, str(request.role)
        self.ran.append((role, key))
        self.during(role)
        request.run_dir.mkdir(parents=True, exist_ok=True)
        if self.fail:
            return RunResult(1, False, request.run_dir / "output.jsonl", None)
        with self.container.session() as s:
            if role == "dev":
                (request.worktree / f"{key}.txt").write_text("done\n")
                git(["add", "-A"], request.worktree)
                git(["commit", "-q", "-m", f"{key}: work"], request.worktree)
                s.tickets.move_stage(key, "pr_open", "dev", "ready for review")
            elif role in ("pr_review", "perf_review", "qa"):
                s.tickets.record_approval(key, role, git(["rev-parse", "HEAD"], request.worktree))
                if role == "perf_review":
                    s.tickets.move_stage(key, "ready_for_qa", role, "fast enough")
                if role == "qa":
                    s.tickets.move_stage(key, "qa_approved", role, "works")
            elif role == "qa_planner":
                s.tickets.record_note(key, role, "qa_plan", '{"checks": [{"category": "ui", "what": "it shows", "how": "open /"}]}')
            elif role in ("product", "staff"):
                s.tickets.add_comment(key, role, f"{role} plan")
                if role == "staff":
                    s.tickets.move_stage(key, "plan_review", role, "agreed")
        return RunResult(0, False, request.run_dir / "output.jsonl", None)


class Forge:
    """Any call at all is something that reached the organization's repo."""

    def __init__(self):
        self.calls: list[str] = []

    def __getattr__(self, name):
        def call(*a, **kw):
            self.calls.append(name)
            return {"ok": False}
        return call


class Now:
    """A tracker, tasks that run at once, and a clock that moves."""

    def __init__(self):
        self.started: list[str] = []

    def start(self, label, work):
        self.started.append(label)
        work()
        return True

    def busy(self):
        return False


class World:
    def __init__(self, tmp_path, automation=None, tickets=("ABC-1",), **agents):
        self.agents, self.forge, self.tasks = Agents(), Forge(), Now()
        ticking = itertools.count(1000)
        config = {"auto_run": False, **agents}
        if automation is not None:
            config.update(auto_run=bool(automation),
                          automation={s: "auto" if s in automation else "manual" for s in SWITCHABLE})
        self.container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"), clock=lambda: float(next(ticking)),
                                        overrides=Overrides(agent_runner=self.agents, forge=self.forge), **config)
        self.agents.container = self.container
        with self.container.session() as s:
            sync(s.conn, payload(projects=[PROJECT_WITH_MERGED], tickets=[ticket(k) for k in tickets]))

    def cycle(self, times=1):
        settings = self.container.settings()
        for _ in range(times):
            with self.container.session() as s:
                s.cycle(settings, self.tasks).run_once(jira_changed=False)

    def do(self, fn):
        with self.container.session() as s:
            return fn(s)

    def stage(self, key="ABC-1"):
        return self.do(lambda s: s.tickets.get(key).stage)

    def at(self, stage, key="ABC-1"):
        self.do(lambda s: set_stage(s.conn, key, stage))

    def notes(self, kind, key="ABC-1"):
        return self.do(lambda s: s.tickets.notes(key, kind))

    def approved_plan(self, key="ABC-1"):
        self.at("plan_review", key)
        self.do(lambda s: s.plan_review().approve(key, confirm=True))

    def roles(self):
        return [r for r, _ in self.agents.ran]


def test_autopilot_runs_an_approved_plan_to_ready_to_dispatch_with_no_click_and_touches_nothing_of_the_orgs(tmp_path):
    w = World(tmp_path, AUTOPILOT)
    w.approved_plan()
    w.cycle(12)
    assert w.stage() == "ready_to_dispatch"
    assert w.roles()[:5] == ["dev", "pr_review", "perf_review", "qa_planner", "qa"] and "PokeRun for ABC-1" in w.tasks.started
    assert set(w.roles()[5:]) <= {"pr_agent"}  # it drafts the pull request, and nothing else
    assert w.forge.calls == [] and w.notes("pr") == [] and w.notes("pushed") == []
    marked = w.notes("auto_start")
    assert "pp-dev" in marked
    runs = w.do(lambda s: s.agent_runs.runs_for("ABC-1"))
    assert {r.output_path.split("/")[-2] for r in runs} <= set(marked)  # every run says the loop started it


def test_autopilot_waits_for_you_to_start_research_then_takes_it_to_your_approval(tmp_path):
    w = World(tmp_path, AUTOPILOT)
    w.at("in_refinement")
    w.cycle(3)
    assert w.agents.ran == []
    w.do(lambda s: s.run_ticket(w.container.settings()).execute(s.run_ticket(w.container.settings()).prepare("ABC-1")))
    assert w.notes("auto_start") == []  # you started this one
    w.cycle(4)
    assert w.roles() == ["product", "staff", "estimator"] and w.stage() == "plan_review"


def test_manual_is_the_default_and_the_loop_does_nothing(tmp_path):
    w = World(tmp_path)
    w.approved_plan()
    w.cycle(3)
    assert w.agents.ran == [] and w.tasks.started == [] and w.stage() == "ready_for_dev"


def test_a_person_s_pass_runs_every_step_under_manual_and_marks_nothing_automatic(tmp_path):
    w = World(tmp_path)
    w.at("in_refinement")
    w.do(lambda s: s.passes(w.container.settings()).run_pass())
    assert w.roles() == ["product"] and w.notes("auto_start") == []


def test_the_old_auto_run_switch_still_starts_everything_including_research(tmp_path):
    w = World(tmp_path, auto_run=True)
    w.at("in_refinement")
    w.cycle(2)
    assert w.roles() == ["product", "staff", "estimator"] and w.container.settings().automation.legacy


@pytest.mark.parametrize("config", [{"automation": AUTOPILOT}, {"auto_run": True}], ids=["autopilot", "old auto_run"])
@pytest.mark.parametrize("stage", ["in_dev", "pr_open", "ready_for_qa", "qa_approved", "ready_to_dispatch"])
def test_a_ticket_with_a_pull_request_opened_outside_is_never_started_until_adopted(tmp_path, config, stage):
    w = World(tmp_path, **config)
    w.at(stage)  # Jira says it is in progress or in review; nothing here ever worked on it
    w.cycle(3)
    assert w.agents.ran == [] and not any("PokeRun" in x for x in w.tasks.started) and w.stage() == stage
    if stage == "pr_open":
        w.do(lambda s: s.tickets.record_note("ABC-1", "user", "adopted", "yes"))
        w.cycle()
        assert w.roles()[0] == "pr_review"


def test_running_a_review_by_hand_does_not_hand_an_outside_ticket_to_the_loop(tmp_path):
    w = World(tmp_path, AUTOPILOT)
    w.at("ready_for_qa")
    w.do(lambda s: s.passes(w.container.settings()).run_agent("pr_review", "ABC-1"))  # makes a pp- branch
    w.cycle(3)
    assert w.roles() == ["pr_review"]


def test_pause_stops_the_loop_even_in_the_middle_of_a_pass(tmp_path):
    w = World(tmp_path, AUTOPILOT, tickets=("ABC-1", "ABC-2"))
    w.approved_plan("ABC-1")
    w.approved_plan("ABC-2")
    w.at("ready_for_qa", "ABC-2")
    w.do(lambda s: s.tickets.record_note("ABC-2", "user", "adopted", "yes"))
    w.agents.during = lambda role: w.do(lambda s: s.pause.pause("you", 1))
    w.cycle(4)
    assert len(w.agents.ran) == 1


def test_a_flag_and_three_failures_stop_the_loop_for_that_ticket(tmp_path):
    w = World(tmp_path, AUTOPILOT)
    w.approved_plan()
    w.agents.fail = True
    w.cycle(8)
    assert w.roles() == ["dev"] * 3
    w2 = World(tmp_path / "b", AUTOPILOT)
    w2.approved_plan()
    w2.do(lambda s: s.tickets.set_flag("ABC-1", "needs-human", "harness", "which API?"))
    w2.cycle(3)
    assert w2.agents.ran == []


def test_only_the_automatic_steps_run(tmp_path):
    w = World(tmp_path, {"dev"})
    w.approved_plan()
    w.cycle(5)
    assert w.roles() == ["dev"] and w.stage() == "pr_open"


@pytest.mark.parametrize("automation,pushes", [({"dev"}, []), ({"pr_agent"}, ["refresh"])])
def test_the_loop_pushes_to_an_open_pull_request_only_with_the_pr_agent_automatic(tmp_path, automation, pushes):
    w = World(tmp_path, automation, pr_replies="auto")
    done: list[str] = []

    class Publish:
        def settle(self): return []
        def refreshable(self): return ["ABC-1"]
        def awaiting_update(self): return []
        def keep_current(self, key, *, confirm): done.append("refresh")

    with w.container.session() as s:
        cycle = s.cycle(w.container.settings(), w.tasks)
        cycle._publish, cycle._reviews = Publish(), None
        cycle.observe()
    assert done == pushes


def test_an_error_reading_a_pull_request_does_not_stop_the_work_on_this_machine(tmp_path):
    w = World(tmp_path, AUTOPILOT, tickets=("ABC-1", "ABC-2"))
    w.at("dispatched", "ABC-2")
    w.do(lambda s: s.tickets.record_note("ABC-2", "harness", "pr", "https://github.com/acme/app/pull/7"))

    def broken(*a, **kw):
        raise RuntimeError("gh: you are not signed in")
    w.forge.pr_feedback = w.forge.pr_state = broken
    w.approved_plan("ABC-1")
    w.cycle(2)
    assert ("dev", "ABC-1") in w.agents.ran


def test_a_planner_that_crashed_goes_again_before_the_other_takes_its_turn(tmp_path):
    w = World(tmp_path, auto_run=True)
    w.at("in_refinement")
    w.agents.fail = True
    w.cycle()
    w.agents.fail = False
    w.cycle(2)
    assert w.roles() == ["product", "product", "staff", "estimator"]
