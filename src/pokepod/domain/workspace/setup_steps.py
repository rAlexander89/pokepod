"""The setup steps, defined once. The web stepper and `pokepod init` both read this list, so they cannot drift. Pure.

A step is `done` when what it needs is saved and valid, `needs attention` when something saved is incomplete or stopped
working, `skipped` when the person chose to leave it for now, and `not started` otherwise. States are worked out from the
config and a few cheap facts, never stored, so an install that already has its settings shows them as done and nothing is
rewritten. Only what a person chose to skip, confirm or dismiss is saved (`Config.setup`).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pokepod.domain.workspace.config import Config
from pokepod.domain.workspace.setup_record import SetupRecord  # noqa: F401  (re-exported for callers)

DONE, ATTENTION, SKIPPED, NOT_STARTED = "done", "needs attention", "skipped", "not started"
UNSET_TEST_COMMANDS = ("", "make test")  # nobody chose: empty, or what every new config starts with


@dataclass(frozen=True)
class Step:
    id: str
    title: str
    why: str
    saves: tuple[str, ...]  # the config keys the step may change, so a save touches nothing else
    test: str = ""  # the check "Test it" runs, if one exists
    skip_costs: str = ""  # what leaving it for later will cost, for the summary


STEPS: tuple[Step, ...] = (
    Step("machine", "This machine", "Pokepod needs git, a Claude login, a browser for page checks and, for GitHub, the gh tool.",
         (), test="machine", skip_costs="agents may fail to start, or QA may not be able to open a browser"),
    Step("jira", "Jira", "Pokepod reads your tickets from a Jira board.", ("boards",), test="jira",
         skip_costs="there are no tickets to work on"),
    Step("repos", "Repos and source control", "Each repo needs to be linked and to say where its code is hosted.",
         ("repos",), test="repos", skip_costs="no pull requests can be opened, and the repo looks local only"),
    Step("commands", "Commands", "Pokepod runs your tests, and installs and builds the project in each checkout.",
         ("agents.test_cmd", "agents.install_cmd", "agents.build_cmd"),
         skip_costs="a merge cannot be checked by your tests"),
    Step("apps", "Apps", "To check a page in a browser, QA needs to know which app to start and how to sign in.",
         ("agents.apps", "agents.app_cmd", "agents.app_url"), test="apps",
         skip_costs="QA cannot browser-check until apps are set up"),
    Step("agent_commands", "What agents may run", "Each role may run only the command patterns you allow. It is off until you turn it on.",
         ("agents.commands",), skip_costs="QA and dev cannot run commands such as a typecheck"),
    Step("automation", "How automatic", "Choose what starts by itself, and how many runs may go at once. Plan approval and dispatch stay yours.",
         ("agents.auto_run", "agents.automation", "agents.max_concurrent_runs"),
         skip_costs="nothing starts by itself, and one run goes at a time"),
    Step("integrations", "PR reviews and integrations", "Turn on the reviews of pull requests and the plugins you use.",
         ("plugins",), skip_costs="pull requests are not reviewed here"),
    Step("sharing", "Sharing", "You may share counts of tokens and finished work with pokepod.ai. It is off until you say yes.",
         ("telemetry",), skip_costs="nothing is shared, which is the safe default"),
    Step("summary", "Summary", "What you chose, what is not finished, and what each skipped step will cost later.", ()),
)
IDS = tuple(s.id for s in STEPS)
CHECKLIST = STEPS[:-1]  # the summary is done when everything before it is


@dataclass(frozen=True)
class Facts:
    """What the config alone cannot say, read cheaply by the caller."""
    missing_paths: tuple[str, ...] = ()  # linked repos whose folder is gone
    test_found: bool = False  # a test command can be found in the repo
    apps_to_set_up: bool = False  # the repo holds several apps and none is saved (#100): QA opens none until then
    app_candidates: bool = False  # the repo has an app the finder recognises
    app_problem: str = ""  # a found or saved app cannot start yet: what is missing


@dataclass(frozen=True)
class Status:
    step: Step
    state: str
    reason: str = ""


def _repos(cfg: Config, facts: Facts) -> tuple[str, str]:
    if not cfg.repos:
        return NOT_STARTED, ""
    bare = [r.name for r in cfg.repos if not r.forge]
    if bare:
        return ATTENTION, f"{', '.join(bare)} has no source control chosen" if len(bare) == 1 else \
            f"{', '.join(bare)} have no source control chosen"
    if facts.missing_paths:
        return ATTENTION, f"the folder for {', '.join(facts.missing_paths)} is gone"
    return DONE, ""


def _chosen_by_default(cfg: Config) -> bool:
    """An install that predates setup, or was already in use: what it has was its own, so valid values count as chosen.
    A new install starts with the bundled plugins on, which nobody chose, so there the person must confirm."""
    return not cfg.setup.started and not is_new(cfg)


def _computed(step_id: str, cfg: Config, facts: Facts) -> tuple[str, str]:
    a, s = cfg.agents, cfg.setup
    if step_id == "machine":
        return (DONE, "") if cfg.repos or "machine" in s.confirmed else (NOT_STARTED, "")
    if step_id == "jira":
        return (DONE, "") if cfg.boards else (NOT_STARTED, "")
    if step_id == "repos":
        return _repos(cfg, facts)
    if step_id == "commands":
        typed = a.test_cmd.strip() not in UNSET_TEST_COMMANDS
        return (DONE, "") if typed or facts.test_found or "commands" in s.confirmed else (NOT_STARTED, "")
    if step_id == "apps":
        if facts.apps_to_set_up:  # several apps and none saved: "not now" leaves it skipped, never done (#100)
            return (SKIPPED, "") if a.apps_skipped else (NOT_STARTED, "")
        saved = bool(a.apps) or bool(a.app_cmd.strip()) or bool(a.app_url.strip())
        if facts.app_problem and a.app_cmd.strip() != "none":
            return ATTENTION, facts.app_problem
        return (DONE, "") if saved or facts.app_candidates else (NOT_STARTED, "")
    if step_id == "agent_commands":
        return (DONE, "") if a.commands or "agent_commands" in s.confirmed else (NOT_STARTED, "")
    if step_id == "automation":
        chosen = "automation" in s.confirmed or (_chosen_by_default(cfg) and (a.auto_run or bool(a.automation)))
        return (DONE, "") if chosen or a.max_concurrent_runs != 1 and _chosen_by_default(cfg) else (NOT_STARTED, "")
    if step_id == "integrations":
        on = "integrations" in s.confirmed or (_chosen_by_default(cfg) and bool(cfg.enabled_plugins()))
        return (DONE, "") if on else (NOT_STARTED, "")
    if step_id == "sharing":
        return (DONE, "") if cfg.telemetry.consent in ("yes", "no") else (NOT_STARTED, "")
    return NOT_STARTED, ""


def statuses(cfg: Config, facts: Facts = Facts()) -> list[Status]:
    """Every step with its state. A broken note from a check wins over `done`; a saved value that is valid wins over a skip."""
    out: list[Status] = []
    for step in CHECKLIST:
        state, reason = _computed(step.id, cfg, facts)
        broken = cfg.setup.broken.get(step.id, "")
        if broken and state in (DONE, NOT_STARTED):
            state, reason = ATTENTION, broken
        elif state == NOT_STARTED and step.id in cfg.setup.skipped:
            state = SKIPPED
        out.append(Status(step, state, reason))
    left = [x for x in out if x.state in (NOT_STARTED, ATTENTION)]
    summary = STEPS[-1]
    out.append(Status(summary, NOT_STARTED if left else DONE, f"{len(left)} step{'s' if len(left) != 1 else ''} left" if left else ""))
    return out


def remaining(sts: list[Status]) -> list[Status]:
    """The steps still open: not started or needing attention. The summary is not counted."""
    return [x for x in sts[:-1] if x.state in (NOT_STARTED, ATTENTION)]


def done_count(sts: list[Status]) -> int:
    return sum(1 for x in sts if x.state == DONE)


def first_open(sts: list[Status]) -> str:
    """Where to resume: the first step still open, or the summary when everything is done or skipped."""
    left = remaining(sts)
    return left[0].step.id if left else STEPS[-1].id


def is_new(cfg: Config) -> bool:
    """A config with nothing in it: the stepper stands in for the board. Anything saved, or a finished or dismissed
    setup, means an install that is already in use."""
    s = cfg.setup
    return not (cfg.repos or cfg.boards or s.finished or s.dismissed or s.skipped or s.confirmed)


def needs_notice(cfg: Config, sts: list[Status]) -> bool:
    """One notice on an install in use, when a step is open and the person has not dismissed it."""
    return not is_new(cfg) and not cfg.setup.dismissed and bool(remaining(sts))


def notice_text(sts: list[Status]) -> str:
    n = len(remaining(sts))
    return f"Finish setting up Pokepod ({n} step{'s' if n != 1 else ''} left)"


def changes(old: dict, new: dict) -> list[tuple[str, str, str]]:
    """What a save would change, as (name, old, new), for the confirm. Only keys that differ, and only where the old
    value is not empty: filling in an empty value needs no confirm."""
    out = []
    for key, value in new.items():
        before = old.get(key)
        if before not in (None, "", [], {}) and before != value:
            out.append((key, str(before), str(value)))
    return out
