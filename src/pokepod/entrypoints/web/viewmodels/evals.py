"""The Evals page: the person's own cases and runs, variants side by side, and what sharing would send."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from pokepod.domain.delivery import worklog
from pokepod.domain.execution import evals
from pokepod.entrypoints.web.viewmodels.base import ViewModel
from pokepod.entrypoints.web.viewmodels.usage import work_numbers


@dataclass
class EvalsViewModel(ViewModel):
    template = "evals.html"
    active = "runs"
    message: str = ""
    cases: list = field(default_factory=list)  # each case with its runs and last result
    variants: list = field(default_factory=list)  # evals.compare rows
    unshared_runs: int = 0
    unshared_paired: int = 0  # of those, paired runs
    preview: str = ""  # the whole of what a share would send, as JSON
    can_send: bool = False  # a server address is set
    endpoint: str = ""
    min_runs: int = evals.MIN_RUNS
    work: dict | None = None  # Dev's reports against the plan, over the tickets that have one (see work_numbers)
    overall_names: dict = field(default_factory=lambda: dict(worklog.OVERALL))
    outcomes: dict | None = None  # blame outcomes of merged changes, as last checked (see application/delivery/outcomes)

    @classmethod
    def load(cls, container, message: str = "") -> "EvalsViewModel":
        s = container.settings()
        with container.session() as session:
            cases, results = session.eval_store.cases(), session.eval_store.results()
            posts = session.eval_preview()
            unshared_paired = session.paired_unshared()
            work = work_numbers(session, container.usage_log().run_usage())
            outcomes = session.outcomes_summary()
        runs: dict[int, list] = {}
        for r in results:
            runs.setdefault(r["case_id"], []).append(r)
        rows = []
        for c in cases:
            mine = runs.get(c["id"], [])
            rows.append({**c, "runs": len(mine), "last": (mine[-1]["passed"] if mine else None), "has_runs": bool(mine)})
        shown = posts[0] if len(posts) == 1 else posts
        return cls(message=message, work=work, outcomes=outcomes, cases=rows, variants=evals.compare(results),
                   unshared_runs=sum(len(p["runs"]) for p in posts), unshared_paired=unshared_paired, preview=json.dumps(shown, indent=2) if posts else "",
                   can_send=bool(s.telemetry_endpoint), endpoint=s.telemetry_endpoint.rstrip("/"))
