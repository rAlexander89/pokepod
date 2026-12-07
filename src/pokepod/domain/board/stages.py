"""Internal stages and the automatic mapping from a Jira project's status names to them.

The workflow has a fixed set of stages. Each team's statuses are matched to them by name. There
are no default status names. Matching never guesses:

- a stage with exactly one matching status is mapped
- a stage with no match, or with several, is unmapped and blocked
- a status that matches more than one stage is left out and reported
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pokepod.domain.shared.stage import WORKFLOW_ORDER, Stage

# Order is the order of the workflow. Patterns are matched against the normalized
# status name (lowercase, punctuation replaced by spaces).
STAGE_PATTERNS: list[tuple[Stage, str]] = [
    (Stage.BACKLOG, r"\bbacklog\b|^to do$"),
    (Stage.IN_REFINEMENT, r"\bin refinement\b"),
    (Stage.READY_FOR_DEV, r"\bready for dev\b|\bready for development\b|\bselected for development\b"),
    (Stage.IN_DEV, r"\bdev in progress\b|\bin development\b|\bin dev\b|^in progress$"),
    (Stage.PR_OPEN, r"\bpr open\b|\bpull request open\b"),
    (Stage.PR_IN_REVIEW, r"\bpr in review\b|\bin review\b"),
    (Stage.READY_FOR_PERF_REVIEW, r"\bready for perf(ormance)? review\b|\bperf review\b"),
    (Stage.READY_FOR_QA, r"\bready for qa\b|\bready for test(ing)?\b"),
    (Stage.QA_APPROVED, r"\bqa approved\b|\bqa passed\b"),
    (Stage.READY_TO_DISPATCH, r"\bready to dispatch\b"),
    (Stage.DISPATCHED, r"\bdispatched\b"),
    (Stage.DONE, r"^done$|\bdeployed to dev\b"),
]
PATTERN_STAGES = [stage for stage, _ in STAGE_PATTERNS]  # the stages a Jira status can be matched to

# A stage that has no Jira status of its own and shares another stage's: plan review is Pokepod's own checkpoint, so as far
# as the team's Jira board goes the ticket is still in refinement, and a sync never moves it.
SHARES_STATUS_WITH: dict[Stage, Stage] = {Stage.PLAN_REVIEW: Stage.IN_REFINEMENT}

STAGES = list(WORKFLOW_ORDER)  # every stage, in the order of the workflow
_COMPILED = [(stage, re.compile(pattern)) for stage, pattern in STAGE_PATTERNS]


@dataclass(frozen=True)
class StageRow:
    stage: str
    status_name: str | None  # None when the stage is unmapped
    reason: str


def normalize(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", name.lower())).strip()


def stages_for(status_name: str) -> list[str]:
    norm = normalize(status_name)
    return [stage for stage, rx in _COMPILED if rx.search(norm)]


def map_project(status_names: list[str]) -> tuple[list[StageRow], list[str]]:
    """Map one project's statuses to stages.

    Returns one row per stage, plus a list of problems: statuses that matched more
    than one stage and were left out.
    """
    problems: list[str] = []
    candidates: dict[str, list[str]] = {stage: [] for stage in PATTERN_STAGES}
    for name in sorted(set(status_names)):
        matches = stages_for(name)
        if len(matches) > 1:
            problems.append(f"status {name!r} matches several stages ({', '.join(matches)}); left out")
        elif matches:
            candidates[matches[0]].append(name)

    rows: list[StageRow] = []
    for stage in PATTERN_STAGES:
        names = candidates[stage]
        if len(names) == 1:
            rows.append(StageRow(stage, names[0], f"matched {names[0]!r} by name"))
        elif not names:
            rows.append(StageRow(stage, None, "no status matches this stage"))
        else:
            rows.append(StageRow(stage, None, f"ambiguous: {', '.join(repr(n) for n in names)}"))
    return rows, problems
