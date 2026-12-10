"""Which steps of a ticket the loop may start by itself, as pure rules.

STEPS is the one table: the Settings page draws it, the config is checked against it, and the planner asks it. A step with
`locked` words is a person's decision: no `Automation` can hold it, whatever a config file or a form says. To add a step,
add a row (and, if an agent runs it, a line in `step_for`).
"""

from __future__ import annotations

from dataclasses import dataclass


POKERUN_EXPLAIN = ("A test run in the Pokepod sandbox. Your ticket is merged with the other approved tickets on a local "
                   "branch that is never pushed, and the tests run there.")


@dataclass(frozen=True)
class Step:
    id: str
    name: str
    does: str
    waiting: str = ""  # what a ticket says while it waits for a person to start this step
    locked: str = ""  # a person's decision: the words shown instead of a switch. Never automatic.


STEPS: tuple[Step, ...] = (
    Step("research", "Research", "Product and Staff plan the ticket. When you start it, they take turns until the plan is ready.",
         "Waiting for you to start research"),
    Step("plan_approval", "Plan approval", "Hands the plan to Dev.", locked="you approve"),
    Step("dev", "Dev", "Writes the code on the ticket's own branch.", "Waiting for you to start Dev"),
    Step("pr_review", "PR review", "Reads the change on this machine.", "Waiting for you to start the PR review"),
    Step("perf_review", "Performance review", "Checks the change for performance problems.",
         "Waiting for you to start the performance review"),
    Step("qa", "QA", "Tests the change.", "Waiting for you to start QA"),
    Step("pokerun_approval", "PokeRun plan approval", "You approve the PokeRun plan before anything in it runs.",
         locked="you approve"),  # shown only while agents.pokerun_approval is on
    Step("pp_dev", "PokeRun", POKERUN_EXPLAIN, "Waiting for you to start the PokeRun"),
    Step("pr_agent", "PR agent", "Drafts the pull request and replies to reviewers. With agents.pr_replies set to auto, replies are posted and follow-ups pushed.",
         "Waiting for you to start the PR agent"),
    Step("replanning", "Re-planning", "Product and Staff plan again after review feedback.",
         "Waiting for you to start re-planning"),
    Step("triage", "Triage", "Looks at a flagged or stuck ticket and may send it back.", "Waiting for you to start triage"),
    Step("dispatch", "Dispatch", "Opens the pull request on the organization's repo.", locked="you press the button"),
)
BY_ID = {s.id: s for s in STEPS}
SWITCHABLE = frozenset(s.id for s in STEPS if not s.locked)
REFINING = ("research", "replanning")  # product and staff take turns: once a person starts it, the turns carry on

AUTOPILOT = frozenset({"dev", "pr_review", "perf_review", "qa", "pp_dev", "pr_agent", "replanning"})
PRESETS = (("manual", "Manual", "Nothing starts by itself."),
           ("autopilot", "Autopilot between my decisions",
            "You start research, approve the plan and dispatch. Everything between runs by itself, except triage."),
           ("custom", "Custom", "Choose each step below."))

OUTSIDE = "Opened outside Pokepod: not automated"


@dataclass(frozen=True)
class Automation:
    """The steps the loop may start. Empty means the loop starts nothing."""
    auto: frozenset[str] = frozenset()
    legacy: bool = False  # from `agents.auto_run` alone, before steps could be chosen

    def __post_init__(self):
        object.__setattr__(self, "auto", frozenset(self.auto) & SWITCHABLE)  # a person's decision is never in here

    @property
    def on(self) -> bool:
        return bool(self.auto)

    def runs(self, step: str) -> bool:
        return step in self.auto

    def allows(self, step: str, *, started: bool = False) -> bool:
        """Whether the loop may start this step now. `started`: a person already started this round of planning."""
        return self.runs(step) or (self.on and started and step in REFINING)

    @property
    def preset(self) -> str:
        if self.legacy:
            return "custom"
        return "manual" if not self.auto else "autopilot" if self.auto == AUTOPILOT else "custom"


def from_config(auto_run: bool, steps) -> Automation:
    """What the config file means. `auto_run` is the master switch, as it always was: off, nothing starts by itself.
    On with no steps chosen is the old all-or-nothing setting: every step that is not a person's decision."""
    if auto_run is not True:
        return Automation()
    if not steps:
        return Automation(SWITCHABLE, legacy=True)
    if not isinstance(steps, dict):
        return Automation()  # a hand edit that cannot be read starts nothing
    return Automation(frozenset(k for k, v in steps.items() if v == "auto"))


def choose(preset: str, steps=()) -> Automation:
    """What a person picked. Refuses (ValueError) to make a person's decision automatic, or a step that does not exist."""
    if preset == "manual":
        return Automation()
    if preset == "autopilot":
        return Automation(AUTOPILOT)
    if preset != "custom":
        raise ValueError(f"no automation preset {preset!r}")
    for step in steps:
        if step not in BY_ID:
            raise ValueError(f"no step {step!r}")
        if BY_ID[step].locked:
            raise ValueError(f"{BY_ID[step].name} is your decision ({BY_ID[step].locked}); it cannot be automatic")
    return Automation(frozenset(steps))


def step_for(stage: str, role: str, *, replanning: bool = False) -> str:
    """The step an agent run on a ticket belongs to."""
    if str(role) == "triage":
        return "triage"
    if str(role) == "qa_planner":
        return "qa"  # it is the first half of QA
    if str(stage) == "in_refinement":
        return "replanning" if replanning else "research"
    return str(role)
