"""Stage order and labels for the pipeline views, in the order a ticket moves through."""

from __future__ import annotations

import re

from pokepod.domain.board import stages as mapping
from pokepod.domain.delivery.pokerun import EXPLAIN
from pokepod.domain.delivery.roles import STAGE_ROLE

STAGE_INFO: dict[str, tuple[str, str]] = {
    "backlog": ("To do", "Not started"),
    "in_refinement": ("In refinement", "Product and Staff"),
    "plan_review": ("Plan review", "You"),
    "ready_for_dev": ("Ready for dev", "Dev"),
    "in_dev": ("In development", "Dev"),
    "pr_open": ("Internal review (new)", "PR review"),      # Pokepod's own PR review agent reading the local pp-<KEY> branch
    "pr_in_review": ("Internal review", "PR review"),
    "ready_for_qa": ("Ready for QA", "QA"),
    "ready_for_perf_review": ("Performance review", "Performance review"),
    "qa_approved": ("QA approved", "PokeRun"),
    "ready_to_dispatch": ("Ready to dispatch", "You"),
    "dispatched": ("With the org (GitHub review)", "The org"),
    "done": ("Done", "Merged by the org"),
}


# Two worlds, named and coloured the same on the Board, the Sprints and Backlog rows, and the ticket page. Pokepod is
# what happens on this machine; Jira and GitHub are what the team and the org see.
WORLDS = {"pokepod": ("Pokepod (internal)", "lav", "pod"),
          "external": ("Jira and GitHub (external)", "sand", "cloud")}
EXTERNAL_STAGES = ("dispatched", "done")  # the org owns these: its reviewers review, and its merge ends them


def world_of(stage: str | None) -> str:
    return "external" if stage in EXTERNAL_STAGES else "pokepod"


def world_tone(stage: str | None) -> str:
    return WORLDS[world_of(stage)][1]


def stage_chip(stage: str | None) -> str:
    """A stage's name with whose it is: "Pokepod: Dev", or "GitHub: With the org (GitHub review)". Never just "Stage"."""
    return f"{'GitHub' if world_of(stage) == 'external' else 'Pokepod'}: {stage_name(stage)}"


def owner_of(stage: str | None) -> str:
    """Whose stage it is, as a chip's owner."""
    return "github" if world_of(stage) == "external" else "pokepod"


SHORT_STAGE = {"dispatched": "With the org"}  # chips are one line: the full name is in the tooltip


def stage_short(stage: str | None) -> str:
    return SHORT_STAGE.get(stage or "") or stage_name(stage)


def stage_name(stage: str | None) -> str:
    """A stage as a person reads it, never its id."""
    return STAGE_INFO.get(stage or "", (str(stage or "unmapped").replace("_", " ").capitalize(), ""))[0]


# The one mapping from role ids (and the bot actors) to the names people read.
ROLE_NAMES = {"product": "Product", "staff": "Staff", "dev": "Dev", "oncall": "On-call", "pr_review": "PR review",
              "perf_review": "Performance review", "qa": "QA", "performance": "Performance", "triage": "Triage",
              "pr_agent": "PR agent", "merge_bot": "Merge bot", "estimator": "Token prediction", "intake": "Intake",
              "qa_planner": "QA planner", "retro": "Work review", "env_scout": "Environment scout", "resolver": "Resolver"}
_ID_IN_TEXT = re.compile(r"(?<![\w/.-])(pr_review|perf_review|pr_agent|merge_bot)(?![\w@/.-])")


def role_name(role: str | None) -> str:
    return ROLE_NAMES.get(str(role or ""), str(role or ""))


def agent_name(role: str | None) -> str:
    """"Dev agent", "PR agent": the role's name, saying "agent" once."""
    name = role_name(role)
    return name if name.endswith("agent") else f"{name} agent"


def role_words(text: str | None) -> str:
    """A line Pokepod wrote ("ABC-1 pr_review: done"), with each role id in it said as its name. Only the ids that are
    not also ordinary words are replaced."""
    return _ID_IN_TEXT.sub(lambda m: ROLE_NAMES[m.group(1)], str(text or ""))


# A chip's state: neutral (waiting), active (running now), good, warn (needs you), bad (failed).
def stage_state(stage: str | None, *, running: bool = False, flagged: bool = False, failed: bool = False) -> str:
    if running:
        return "active"
    if failed:
        return "bad"
    if stage == "done":
        return "good"
    if flagged or stage in ("plan_review", "ready_to_dispatch"):
        return "warn"
    return "neutral"


def jira_state(status: str | None) -> str:
    word = (status or "").lower()
    if word in ("done", "closed", "resolved", "released"):
        return "good"
    return "bad" if "block" in word else "neutral"


def pr_state(words: str | None, decision: str | None = "") -> str:
    """The tone of a pull request from the words that describe it and the reviewers' decision."""
    said = (words or "").lower()
    if decision == "CHANGES_REQUESTED" or said.startswith("closed") or any(w in said for w in ("changes requested", "fail", "conflict")):
        return "bad"
    good = said.startswith(("merged", "ready to merge", "approved")) or (decision == "APPROVED" and not said.startswith("not mergeable"))
    return "good" if good else "neutral"


def ordered_stages() -> list[dict]:
    """Every stage in workflow order, with its label, owner, and agent role."""
    out = []
    for name in mapping.STAGES:
        label, owner = STAGE_INFO.get(name, (name, ""))
        out.append({"name": name, "label": label, "owner": owner,
                    "role": STAGE_ROLE.get(name)})
    return out


def progress(current: str | None) -> list[dict]:
    """The stages with each one marked done, current, or to come, for a ticket's timeline."""
    stages = ordered_stages()
    names = [s["name"] for s in stages]
    idx = names.index(current) if current in names else -1
    for i, s in enumerate(stages):
        s["state"] = "done" if i < idx else "current" if i == idx else "todo"
    return stages


# The steps a ticket goes through, in order. Each is "happening now" at the stages listed with it.
FLOW = [
    ("dev_work", "Dev", ("in_dev",)),
    ("pr_review", "Internal PR review", ("pr_open", "pr_in_review")),
    ("perf_code", "Performance review (code)", ("ready_for_perf_review",)),
    ("qa", "QA", ("ready_for_qa",)),
    ("ppdev", "PokeRun", ("qa_approved",)),
    ("dispatch", "Dispatch PR", ("ready_to_dispatch",)),
    ("org", "Merged by the org", ("dispatched",)),
]
_RANK = ["in_dev", "pr_open", "pr_in_review", "ready_for_perf_review", "ready_for_qa", "qa_approved",
         "ready_to_dispatch", "dispatched", "done"]


def flow_states(stage: str | None, *, last_run_failed: bool, flagged: bool = False, pr_checks: str = "none",
                pr_closed: bool = False) -> list[dict]:
    """Each step with its state: done (green), current (yellow), failed (red), or todo.

    A step is failed only where the ticket is now and its last agent run failed or it is flagged.
    """
    rank = _RANK.index(stage) if stage in _RANK else -1
    out = []
    for key, label, at in FLOW:
        first = min(_RANK.index(s) for s in at)
        if stage in at:
            bad = last_run_failed or flagged or (key == "org" and (pr_closed or pr_checks == "failed"))
            state = "failed" if bad else "current"
        elif stage == "done" or (rank > first and stage in _RANK):
            state = "done"
        else:
            state = "todo"
        out.append({"key": key, "label": label, "state": state, "title": EXPLAIN if key == "ppdev" else ""})
    # Mark what comes next, so a ticket that is waiting between steps does not look the same all the way along: the step
    # after the one it is at, or the first step when it has not reached any (a ticket waiting for dev).
    if stage != "done" and stage is not None:
        at = [i for i, s in enumerate(out) if s["state"] in ("current", "failed")]
        nxt = at[-1] + 1 if at else next((i for i, s in enumerate(out) if s["state"] == "todo"), None)
        if nxt is not None and nxt < len(out) and out[nxt]["state"] == "todo":
            out[nxt]["state"] = "next"
    return out


IN_PROGRESS_STAGES = {"backlog", "in_refinement", "plan_review", "ready_for_dev", "in_dev",
                      "pr_open", "pr_in_review", "ready_for_perf_review", "ready_for_qa", "qa_approved"}
DEVELOPMENT_STAGES = {"ready_to_dispatch", "dispatched"}
