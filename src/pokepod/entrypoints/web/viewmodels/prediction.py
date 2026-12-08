"""Token predictions as the pages show them, and the telemetry question."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from pokepod.domain.execution import prediction as rules
from pokepod.entrypoints.web.viewmodels.base import ViewModel

OUTCOMES = {"": "Open", "merged": "Merged", "closed": "Closed unmerged", "abandoned": "Abandoned", "replaced": "Planned again"}


def _tokens(rows) -> list[dict]:
    return [{"model": rules.label(r.get("model", "")), **{k: f"{int(r.get(k, 0)):,}" for k in rules.KINDS}} for r in rows or []]


def row_view(row: dict) -> dict:
    """One stored prediction, with its numbers as words."""
    result = row["result"]
    done = row["outcome"] not in ("", "replaced")
    diff, pct = row["difference"], row["difference_pct"]
    return {
        "key": row["ticket_key"], "version": row["version"],
        "planned_by": row["plan_model"], "planning_total": f"{rules.counted(row['planning'].get('tokens') or []):,}",
        "nature": rules.NATURES.get(row["nature"], row["nature"]), "area": rules.AREAS.get(row["area"], row["area"]),
        "model": rules.label(row["chosen_model"] or row["dev_model"]), "predicted_model": rules.label(row["dev_model"]),
        "ended_model": rules.label(result.get("dev_model", "")) if result else "",
        "reasoning": row["prediction"].get("reasoning", ""),
        "predicted_total": f"{rules.counted(row['prediction'].get('tokens') or []):,}",
        "actual_total": f"{rules.counted(result.get('tokens') or []):,}" if result else "",
        "predicted": _tokens(row["prediction"].get("tokens")), "actual": _tokens(result.get("tokens")),
        "difference": "" if diff is None else f"{diff:+,}", "percent": "" if pct is None else f"{pct:+.1f}%",
        "over": diff is not None and diff > 0, "done": done, "outcome": OUTCOMES.get(row["outcome"], row["outcome"]),
        "sent_back": result.get("sent_back", ""), "switches": result.get("switches", ""),
        "unmeasured": result.get("unmeasured_runs", 0), "why": result.get("explanation", ""),
    }


def ticket_card(session, settings, key: str, stage: str) -> dict | None:
    """The ticket page's prediction: the latest one, and while the plan waits, the models the person may choose. A
    record that cannot be read leaves the card off; the rest of the page still shows."""
    try:
        return _ticket_card(session, settings, key, stage)
    except Exception:
        return None


def _ticket_card(session, settings, key: str, stage: str) -> dict | None:
    predictions = session.predictions(settings)
    row = predictions.current(key)
    waiting = stage == "plan_review"
    if row is None and not (waiting and predictions.enabled):
        return None
    card = {"row": row_view(row) if row else None, "waiting": waiting, "enabled": predictions.enabled,
            "choices": [], "selected": "", "switches": predictions.switches(key)}
    if waiting and row and row["outcome"] == "" and predictions.enabled:
        card["choices"] = list(predictions.allowed("dev"))
        card["selected"] = predictions.model_for("dev", key)
    return card


def by_planning_model(session) -> list[dict]:
    """Which planning model works, by kind of ticket: finished and re-planned rows, averaged over the ones that merged."""
    groups: dict[tuple, list] = {}
    for row in session.prediction_store.with_outcome("merged", "closed", "abandoned", "replaced"):
        if row["plan_model"]:
            groups.setdefault((row["nature"], row["plan_model"]), []).append(row)

    def average(rows, value) -> str:
        return f"{round(sum(value(r) for r in rows) / len(rows)):,}" if rows else ""

    out = []
    for (nature, model), rows in sorted(groups.items()):
        merged = [r for r in rows if r["outcome"] == "merged"]
        out.append({
            "nature": rules.NATURES.get(nature, nature), "model": model, "plans": len(rows), "merged": len(merged),
            "again": sum(r["outcome"] == "replaced" for r in rows),
            "planning": average(rows, lambda r: rules.counted(r["planning"].get("tokens") or [])),
            "building": average(merged, lambda r: rules.counted(r["result"].get("tokens") or [])),
            "sent_back": f"{sum(r['result'].get('sent_back', 0) for r in merged) / len(merged):.1f}" if merged else "",
            "dev_models": ", ".join(sorted({r["result"].get("dev_model", "") for r in merged} - {""})),
        })
    return out


def recent(session) -> list[dict]:
    return [row_view(r) for r in session.prediction_store.newest(50)]


@dataclass
class TelemetryViewModel(ViewModel):
    template = "telemetry.html"
    active = "settings"
    consent: str = ""
    has_endpoint: bool = False
    endpoint: str = ""
    sample_ticket: str = ""
    sample_plan: str = ""
    payload: str = ""
    message: str = ""
    kept_back: list = field(default_factory=list)

    @classmethod
    def load(cls, container, message: str = "") -> "TelemetryViewModel":
        s = container.settings()
        return cls(consent=s.telemetry_consent, has_endpoint=bool(s.telemetry_endpoint), endpoint=s.telemetry_endpoint,
                   sample_ticket=rules.SAMPLE_TICKET, sample_plan=rules.SAMPLE_PLAN,
                   message=message,
                   payload=json.dumps(rules.telemetry_payload(rules.SAMPLE_ROW), indent=2),
                   kept_back=["Your code, diffs and file names", "Ticket keys, titles, descriptions and comments",
                              "The reasons the agents wrote", "Repository, company, branch and user names",
                              "Any model name that is not a published one (sent as \"other\")"])


_BOOKKEEPING = ("from_run", "from_event", "plan_at")  # where grading starts counting: nothing a person reads


def export_records(container) -> list[dict]:
    """Every prediction kept on this machine, oldest first, for the person to download. A finished one also carries
    exactly what sharing would send, under `shared`."""
    with container.session() as s:
        rows = s.prediction_store.newest(1_000_000)
    records = []
    for row in reversed(rows):
        record = {k: v for k, v in row.items() if k not in _BOOKKEEPING}
        if row.get("outcome"):
            try:
                record["shared"] = rules.telemetry_payload(row)
            except Exception:
                record["shared"] = None  # a record that cannot be built is not sent either
        records.append(record)
    return records


@dataclass
class PredictionsViewModel(ViewModel):
    template = "predictions.html"
    active = "settings"
    total: int = 0
    finished: int = 0

    @classmethod
    def load(cls, container) -> "PredictionsViewModel":
        records = export_records(container)
        return cls(total=len(records), finished=sum(1 for r in records if r.get("outcome")))
