"""Which steps the loop may start: the table, what the config means, and what the planner holds back."""
import pytest

from pokepod.domain.delivery.pipeline import IdleFacts, PassTicket, TicketFacts, idle_reason, owned, plan_pass
from pokepod.domain.shared import automation as auto
from pokepod.domain.shared.automation import AUTOPILOT, OUTSIDE, SWITCHABLE, Automation, choose, from_config
from pokepod.domain.shared.concurrency import Limits
from pokepod.domain.workspace.config import Config, ConfigError

PILOT = Automation(AUTOPILOT)
HUMAN = ("plan_approval", "dispatch")


@pytest.mark.parametrize("step", HUMAN)
def test_plan_approval_and_dispatch_can_never_be_automatic(step):
    assert step not in SWITCHABLE and step not in AUTOPILOT
    assert not Automation(frozenset({step})).runs(step) and not Automation(frozenset({step})).on
    assert not from_config(True, {step: "auto"}).runs(step)
    assert not from_config(True, {}).runs(step)  # the old auto_run setting never meant them either
    with pytest.raises(ValueError, match="your decision"):
        choose("custom", [step])
    cfg = Config()
    with pytest.raises(ConfigError, match="your decision"):
        cfg.set_automation("custom", ["dev", step])
    assert cfg.agents.automation == {} and cfg.agents.auto_run is False  # nothing was changed


def test_a_new_config_is_manual_and_the_old_switch_keeps_meaning_every_step():
    new = Config()
    assert from_config(new.agents.auto_run, new.agents.automation) == Automation()
    assert Automation().preset == "manual" and not Automation().on
    old = Config.from_dict({"agents": {"auto_run": True}})
    mapped = from_config(old.agents.auto_run, old.agents.automation)
    assert mapped.legacy and mapped.auto == SWITCHABLE and mapped.preset == "custom"
    assert from_config(False, {"dev": "auto"}) == Automation()  # auto_run off stops everything, whatever the steps say
    assert from_config(True, "dev") == Automation()  # unreadable: nothing starts


def test_presets_are_saved_and_read_back():
    cfg = Config()
    cfg.set_automation("autopilot")
    again = Config.from_dict(cfg.to_dict()).agents
    chosen = from_config(again.auto_run, again.automation)
    assert chosen.preset == "autopilot" and not chosen.runs("research") and not chosen.runs("triage")
    assert again.automation["research"] == "manual" and "dispatch" not in again.automation
    cfg.set_automation("manual")
    assert cfg.agents.auto_run is False and from_config(False, cfg.agents.automation).preset == "manual"
    assert choose("custom", ["qa"]).preset == "custom"


# --- the planner -----------------------------------------------------------------------------------

def t(key, stage, sprint="active", flags=()):
    return PassTicket(key, stage, tuple(flags), None, sprint)


def one(stage, chosen, **facts):
    base = {"refinement_role": "product" if stage == "in_refinement" else None,
            "pr_work": stage in ("dispatched", "ready_to_dispatch")}
    [action] = plan_pass([t("K-1", stage)], {"K-1": TicketFacts(**{**base, **facts})}, automation=chosen)
    return action


STEP_STAGES = [("research", "in_refinement", {}), ("replanning", "in_refinement", {"replanning": True}),
               ("dev", "ready_for_dev", {}), ("dev", "in_dev", {}), ("pr_review", "pr_open", {}),
               ("pr_review", "pr_in_review", {}), ("perf_review", "ready_for_perf_review", {}),
               ("qa", "ready_for_qa", {}), ("pr_agent", "dispatched", {})]


@pytest.mark.parametrize("step,stage,facts", STEP_STAGES)
def test_each_step_runs_only_when_it_is_automatic_and_a_person_s_pass_runs_it_anyway(step, stage, facts):
    on = one(stage, Automation(frozenset({step})), **facts)
    assert on.skipped is None
    off = one(stage, Automation(SWITCHABLE - {step}), **facts)
    assert off.skipped == auto.BY_ID[step].waiting and off.extra["wait"] == "manual"
    assert one(stage, None, **facts).skipped is None


def test_autopilot_does_not_start_research_but_finishes_a_round_a_person_started():
    assert one("in_refinement", PILOT).skipped == "Waiting for you to start research"
    assert one("in_refinement", PILOT, research_started=True, refinement_role="staff").skipped is None
    assert one("in_refinement", Automation(), research_started=True).skipped  # loop off: nothing carries on


@pytest.mark.parametrize("stage", ["in_dev", "pr_open", "pr_in_review", "ready_for_perf_review", "ready_for_qa"])
def test_a_ticket_started_outside_pokepod_is_never_planned_by_the_loop_whatever_is_switched_on(stage):
    assert not owned(stage)
    action = one(stage, Automation(SWITCHABLE, legacy=True), owned=False)
    assert action.skipped == OUTSIDE and action.extra["wait"] == "outside"
    assert one(stage, None, owned=False).skipped is None  # a person may still run it


def test_what_makes_a_ticket_pokepods():
    for stage in ("in_refinement", "ready_for_dev"):
        assert owned(stage)
    for stage in ("in_dev", "pr_open", "ready_for_qa", "qa_approved", "ready_to_dispatch", "dispatched"):
        assert owned(stage, dev_worked=True) and owned(stage, dispatched_here=True) and owned(stage, adopted=True)
    assert owned("in_dev", plan_approved=True) and not owned("pr_open", plan_approved=True)


def test_work_done_elsewhere_does_not_hold_the_loops_dev_slot():
    tickets = [t("K-1", "in_dev"), t("K-2", "ready_for_dev")]
    facts = {"K-1": TicketFacts(owned=False), "K-2": TicketFacts()}
    assert [(a.key, a.skipped) for a in plan_pass(tickets, facts, automation=PILOT)] == [("K-1", OUTSIDE), ("K-2", None)]


def test_flags_failures_sprints_and_limits_still_stop_the_loop():
    assert plan_pass([t("K-1", "pr_open", flags=("needs-human",))], {}, automation=PILOT) == []
    assert plan_pass([t("K-1", "pr_open", sprint="closed")], {}, automation=PILOT) == []
    assert "run limit" in one("ready_for_qa", PILOT, failed_in_a_row=3).skipped
    assert "run limit" in one("in_refinement", Automation(SWITCHABLE), failed_in_a_row=3).skipped
    held = plan_pass([t("K-1", "pr_open")], {"K-1": TicketFacts()}, Limits(total=1), [("qa", "K-9")], PILOT)
    assert "runs in flight" in held[0].skipped


def idle(stage, role, chosen=PILOT, **kw):
    return idle_reason(IdleFacts(stage=stage, flags=(), sprint_state="active", paused=False, role=role,
                                 automation=chosen, **kw))


def test_a_ticket_says_what_it_waits_for_only_while_the_loop_is_on():
    waiting = idle("in_refinement", "product")
    assert waiting == {"why": "Waiting for you to start research.", "can_run": True, "wait": "manual", "step": "research"}
    assert idle("in_refinement", "product", Automation()) is None  # Manual: as before
    assert idle("in_refinement", "product", None) is None
    assert idle("ready_for_qa", "qa") is None
    assert idle("pr_open", "pr_review", owned=False)["why"] == f"{OUTSIDE}."
    assert idle("pr_open", "pr_review", Automation(), owned=False) is None
    assert "failed" in idle("in_refinement", "product", failed_in_a_row=3)["why"]


def test_a_new_install_starts_nothing_by_itself_and_an_existing_one_keeps_what_it_had(tmp_path):
    from pokepod.adapters.config import workspace as cfgmod
    path = tmp_path / "workflow.json"
    new = cfgmod.load(path)
    assert not new.agents.auto_run and from_config(new.agents.auto_run, new.agents.automation).preset == "manual"
    for saved in ('{}', '{"agents": {}}', '{"agents": {"auto_run": false}}'):
        path.write_text(saved)
        old = cfgmod.load(path)
        assert from_config(old.agents.auto_run, old.agents.automation).preset == "manual", saved
