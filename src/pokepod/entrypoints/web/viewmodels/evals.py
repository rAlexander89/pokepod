"""The Evals page: the person's own cases and runs, variants side by side, and what sharing would send."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from pokepod.domain.execution import evals
from pokepod.entrypoints.web.viewmodels.base import ViewModel


@dataclass
class EvalsViewModel(ViewModel):
    template = "evals.html"
    active = "runs"
    message: str = ""
    cases: list = field(default_factory=list)  # each case with its runs and last result
    variants: list = field(default_factory=list)  # evals.compare rows
    unshared_runs: int = 0
    preview: str = ""  # the whole of what a share would send, as JSON
    can_send: bool = False  # a server address is set
    endpoint: str = ""
    min_runs: int = evals.MIN_RUNS

    @classmethod
    def load(cls, container, message: str = "") -> "EvalsViewModel":
        s = container.settings()
        with container.session() as session:
            cases, results = session.eval_store.cases(), session.eval_store.results()
            posts = session.eval_preview()
        runs: dict[int, list] = {}
        for r in results:
            runs.setdefault(r["case_id"], []).append(r)
        rows = []
        for c in cases:
            mine = runs.get(c["id"], [])
            rows.append({**c, "runs": len(mine), "last": (mine[-1]["passed"] if mine else None), "has_runs": bool(mine)})
        shown = posts[0] if len(posts) == 1 else posts
        return cls(message=message, cases=rows, variants=evals.compare(results),
                   unshared_runs=sum(len(p["runs"]) for p in posts), preview=json.dumps(shown, indent=2) if posts else "",
                   can_send=bool(s.telemetry_endpoint), endpoint=s.telemetry_endpoint.rstrip("/"))
