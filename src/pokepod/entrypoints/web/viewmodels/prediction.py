"""Token predictions as the pages show them, and the telemetry question."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from pokepod.domain.execution import prediction as rules
from pokepod.entrypoints.web.pipeline import role_name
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


def _sum(rows: list[dict]) -> dict:
    return {kind: sum(int(r.get(kind) or 0) for r in rows) for kind in rules.KINDS}


def _words(counts: dict) -> dict:
    return {kind: f"{counts[kind]:,}" for kind in rules.KINDS}


def standing(row: dict | None, runs: list[dict]) -> dict:
    """One ticket's numbers: what was predicted, what was used, and where that leaves it. The ticket page and the sprint
    page both read this, so they agree. Used is what grading counts: new input, output and cache writes."""
    measured = [r for r in runs if r["model"] is not None]
    predicted = rules.counted(row["prediction"].get("tokens") or []) if row else None
    if row and row["outcome"] not in ("", "replaced"):
        used, diff, pct = rules.counted(row["result"].get("tokens") or []), row["difference"], row["difference_pct"]
        state = "not graded" if diff is None else "over" if diff > 0 else "under"
    else:  # not finished: counted since the prediction, and not a miss yet
        used = rules.counted([r for r in measured if not row or r["id"] > row["from_run"]])
        diff = pct = None
        state = "in progress" if row else "not predicted"
    return {"predicted": predicted, "used": used, "difference": diff, "percent": pct, "state": state,
            "models": list(dict.fromkeys(rules.label(r["model"]) for r in measured))}


def model_chip(session, settings, key: str, next_role: str | None, running_role: str | None) -> str:
    """"Dev · model": who is running now and on what, else the last run, else what the next run would use."""
    try:
        predictions = session.predictions(settings)
        measured = [r for r in session.prediction_store.runs_since(key, 0) if r["model"] is not None]
        if running_role or not measured:
            role = running_role or next_role
            if not role:
                return ""
            model = rules.label(predictions.model_for(role, key))
        else:
            role, model = measured[-1]["role"], rules.label(measured[-1]["model"])
        earlier = [m for m in dict.fromkeys(rules.label(r["model"]) for r in measured if r["role"] == role) if m != model]
        was = f" (was {', '.join(earlier)})" if earlier else ""
        return f"{role_name(role)} · {model}{was}"
    except Exception:
        return ""  # a record that cannot be read never takes the page down


def ticket_tokens(session, key: str) -> dict:
    """The ticket page's Tokens section: every run, the totals and each model's share."""
    runs = session.prediction_store.runs_since(key, 0)
    measured = [r for r in runs if r["model"] is not None]
    row = session.prediction_store.latest(key)
    total = rules.counted(measured)
    shares = []
    for model in dict.fromkeys(r["model"] for r in measured):
        counts = _sum([r for r in measured if r["model"] == model])
        mine = rules.counted([counts])
        shares.append({"model": rules.label(model), **_words(counts), "share": f"{100 * mine / total:.0f}%" if total else ""})
    return {"row": row_view(row) if row else None, "standing": standing(row, runs),
            "runs": [{"role": role_name(r["role"]), "model": rules.label(r["model"]), **_words(_sum([r]))} for r in measured],
            "totals": _words(_sum(measured)), "shares": shares, "unmeasured": len(runs) - len(measured)}


def sprint_tokens(session, tickets: list[dict]) -> dict:
    """The sprint's Tokens table, the tickets furthest over their prediction first."""
    rows = []
    for t in tickets:
        found = standing(session.prediction_store.latest(t["key"]), session.prediction_store.runs_since(t["key"], 0))
        rows.append({"key": t["key"], "summary": t.get("summary", ""), "stage": t.get("stage_label") or t.get("stage", ""), **found})
    rows.sort(key=lambda r: (r["percent"] is None, -(r["percent"] or 0), r["key"]))
    finished = [r for r in rows if r["state"] in ("over", "under")]
    predicted, used = sum(r["predicted"] or 0 for r in finished), sum(r["used"] for r in finished)
    return {"rows": rows, "predicted": predicted, "used": used, "difference": used - predicted,
            "percent": round(100 * (used - predicted) / predicted, 1) if predicted else None,
            "over": sum(r["state"] == "over" for r in rows), "under": sum(r["state"] == "under" for r in rows),
            "open": sum(r["state"] == "in progress" for r in rows), "all_used": sum(r["used"] for r in rows)}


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
    share: str = ""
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
        return cls(consent=s.telemetry_consent, share=s.telemetry_share, has_endpoint=bool(s.telemetry_endpoint), endpoint=s.telemetry_endpoint,
                   sample_ticket=rules.SAMPLE_TICKET, sample_plan=rules.SAMPLE_PLAN,
                   message=message,
                   payload=json.dumps(rules.telemetry_payload(rules.SAMPLE_ROW, rules.SAMPLE_WORK, True), indent=2),
                   kept_back=["Your code, diffs and file names", "Ticket keys, titles, descriptions and comments",
                              "The reasons the agents wrote", "Repository, company, branch and user names",
                              "Any model name that is not a published one (sent as \"other\")"])


_BOOKKEEPING = ("from_run", "from_event", "plan_at", "telemetry_token")  # where grading starts counting: nothing a person reads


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
