"""Token predictions: the fixed categories, the arithmetic, which model a run gets, and what telemetry may say.

A prediction is made after the plan and graded against what the runs really used. Tokens are the measure, kept per model
and per kind. The agent that predicts only chooses from the lists here and writes numbers; the grading is code.

Telemetry is built by `telemetry_payload` and nowhere else. Everything in it is either a number or a word from a list in
this file, so ticket text, code, file names, ticket keys and repository names have no way into it.
"""

from __future__ import annotations

MODELS = ("claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")
# Planning: staff takes these in turn when rotation is on. With it off, staff plans on the strongest of them, so that dev
# can build from the plan on a cheaper one.
PLAN_ROTATION = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")

NATURES = {
    "bug_fix": "Bug fix", "security_fix": "Security fix", "feature": "New feature", "new_endpoint": "New endpoint",
    "endpoint_refactor": "Endpoint refactor", "refactor": "Refactor", "data_transform": "Combine or change data types",
    "data_migration": "Data migration", "ui": "User interface", "performance": "Performance",
    "infrastructure": "Infrastructure", "tests": "Tests", "docs": "Documentation", "other": "Other",
}
AREAS = {
    "router": "Router", "middleware": "Middleware", "api": "API", "auth": "Sign-in and permissions",
    "business_logic": "Business logic", "data_model": "Data model", "database": "Database", "ui": "User interface",
    "integration": "Outside service", "build": "Build and CI", "infrastructure": "Infrastructure",
    "tooling": "Tooling", "other": "Other",
}

KINDS = ("new_input", "output", "cache_write", "cache_read")
# What the over/under is measured in. Cache reads are far larger than the rest and mostly measure how long a session
# ran, so they are kept beside the number rather than inside it.
COUNTED = ("new_input", "output", "cache_write")
OUTCOMES = ("merged", "closed", "abandoned", "replaced")
MAX_SWITCHES = 3  # per prediction: a dev agent that keeps changing model needs a person, not another change
MAX_TOKENS = 10 ** 10
MAX_TEXT = 1200


class TelemetryRejected(Exception):
    """The server will never take this record (it is not what it accepts), so sending it again is no use."""


class PredictionError(ValueError):
    """A prediction, a switch or an explanation that cannot be accepted. The message says why."""


def label(model: str) -> str:
    return model or "CLI default"


def clean_tokens(rows) -> list[dict]:
    """The predicted tokens as [{model, new_input, output, cache_write, cache_read}], one row per model."""
    if not isinstance(rows, list) or not rows:
        raise PredictionError("tokens must be a list with one entry per model you expect to be used")
    out: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict) or not str(row.get("model", "")).strip():
            raise PredictionError("every tokens entry needs a model")
        model = str(row["model"]).strip()
        entry = out.setdefault(model, {"model": model, **{k: 0 for k in KINDS}})
        for kind in KINDS:
            value = row.get(kind, 0)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= MAX_TOKENS:
                raise PredictionError(f"{kind} for {model} must be a number of tokens, 0 or more")
            entry[kind] += int(value)
    if counted(list(out.values())) <= 0:
        raise PredictionError("the prediction is zero tokens; predict what the work will use")
    return list(out.values())


def counted(rows: list[dict]) -> int:
    return sum(int(row.get(kind, 0)) for row in rows for kind in COUNTED)


def difference(predicted: list[dict], actual: list[dict]) -> tuple[int, float | None]:
    """(actual minus predicted, the same as a percentage of the prediction). Positive means more was used."""
    expected, used = counted(predicted), counted(actual)
    return used - expected, round((used - expected) * 100 / expected, 1) if expected else None


def pick_model(*wanted: str, allowed: tuple[str, ...] = (), fallback: str = "") -> str:
    """The first wanted model the agent is allowed. With no list, anything is allowed. With a list and nothing wanted
    on it: the fallback if listed, else the first listed."""
    for model in wanted:
        if model and (not allowed or model in allowed):
            return model
    if allowed:
        return fallback if fallback in allowed else allowed[0]
    return fallback


# --- telemetry --------------------------------------------------------------------------------

TELEMETRY_SCHEMA = 1


def _public(model: str) -> str:
    """A model's name only when it is one of the published ones: a custom name can carry a company or an account."""
    return model if model in MODELS else "other"


def _public_tokens(rows) -> list[dict]:
    merged: dict[str, dict] = {}
    for row in rows or []:
        name = _public(str(row.get("model", "")))
        entry = merged.setdefault(name, {"model": name, **{k: 0 for k in KINDS}})
        for kind in KINDS:
            entry[kind] += int(row.get(kind, 0))
    return [merged[name] for name in sorted(merged)]


def _word(value, vocabulary) -> str:
    return value if value in vocabulary else "other"


def telemetry_payload(row: dict, work: dict | None = None, public: bool = False) -> dict:
    """What is sent about one finished prediction. `row` is a stored prediction. Built field by field: nothing in the row
    is copied across whole, and no free text is read at all.

    `work` is `worklog.public(...)`: planned against done. With it the record is schema 2, and says whether the person
    agreed that it may be listed on pokepod.ai. Without it, it is the schema 1 record people first agreed to."""
    prediction, result = row.get("prediction") or {}, row.get("result") or {}
    percent = row.get("difference_pct")
    return {
        **({} if work is None else {"work": work, "public": bool(public)}),
        "schema": TELEMETRY_SCHEMA if work is None else TELEMETRY_SCHEMA + 1,
        # about the plan: who wrote it, what writing it took, and its shape. Never a word of it.
        "plan": {"model": _public(str(row.get("plan_model", ""))),
                 "tokens": _public_tokens((row.get("planning") or {}).get("tokens")),
                 "version": int(row.get("version", 1)),
                 "length_characters": round(int((row.get("planning") or {}).get("characters", 0)), -2)},
        "nature": _word(row.get("nature"), NATURES),
        "area": _word(row.get("area"), AREAS),
        "outcome": _word(row.get("outcome"), OUTCOMES),
        "predicted": {"dev_model": _public(str(row.get("dev_model", ""))),
                      "tokens": _public_tokens(prediction.get("tokens"))},
        "actual": {"dev_model": _public(str(result.get("dev_model", ""))),
                   "tokens": _public_tokens(result.get("tokens")),
                   "model_switches": int(result.get("switches", 0)), "sent_back": int(result.get("sent_back", 0)),
                   "unmeasured_runs": int(result.get("unmeasured_runs", 0))},
        "difference_tokens": None if row.get("difference") is None else int(row["difference"]),
        "difference_percent": None if percent is None else float(percent),
    }


# The consent screen's example: a sensitive ticket, and the row it would be. Only `telemetry_payload(SAMPLE_ROW)` leaves.
SAMPLE_TICKET = ("Remove the hard-coded admin email from the access check in the request middleware: anyone who sends it "
                 "as a header gets past sign-in. Verify the signed token's role claim instead.")
SAMPLE_PLAN = ("In middleware/access.py, drop the ADMIN_EMAIL comparison in require_admin(). Read the role claim from the "
               "verified token with tokens.verify(). Add tests: a forged header is refused, an admin token passes.")
SAMPLE_ROW = {
    "ticket_key": "ACME-412", "nature": "security_fix", "area": "middleware", "outcome": "merged",
    "dev_model": "claude-sonnet-5-5", "plan_model": "claude-opus-5-5", "version": 1,
    "planning": {"characters": 640, "tokens": [{"model": "claude-opus-5-5", "new_input": 21000, "output": 4000, "cache_write": 18000,
                             "cache_read": 160000}]},
    "prediction": {"reasoning": "One check to replace, plus tests for the header bypass.",
                   "tokens": [{"model": "claude-sonnet-5-5", "new_input": 40000, "output": 18000,
                               "cache_write": 60000, "cache_read": 900000}]},
    "result": {"dev_model": "claude-opus-5-5", "switches": 1, "sent_back": 1, "unmeasured_runs": 0,
               "explanation": "The token had no role claim, so one had to be added where tokens are issued.",
               "tokens": [{"model": "claude-sonnet-5-5", "new_input": 38000, "output": 15000, "cache_write": 55000,
                           "cache_read": 800000},
                          {"model": "claude-opus-5-5", "new_input": 22000, "output": 14000, "cache_write": 30000,
                           "cache_read": 400000}]},
    "difference": 56000, "difference_pct": 47.5,
}
SAMPLE_WORK = {
    "plan_by": "staff",
    "kinds": [{"kind": "logic", "planner_planned": 2, "dev_done": 1, "dev_changed": 1, "dev_not_needed": 0, "dev_added": 0,
               "review_not_needed": 0},
              {"kind": "investigation", "planner_planned": 1, "dev_done": 0, "dev_changed": 0, "dev_not_needed": 1,
               "dev_added": 0, "review_not_needed": 1}],
    "review_verdict": "too_big",
    "qa": {"planner_checks": 2, "qa_passed": 2, "qa_failed": 0, "qa_not_run": 0, "review_verdict": "useful"},
    "agents": [{"agent": "product", "runs": 1, "tokens": 14000}, {"agent": "staff", "runs": 1, "tokens": 29000},
               {"agent": "dev", "runs": 2, "tokens": 174000}, {"agent": "qa_planner", "runs": 1, "tokens": 9000},
               {"agent": "qa", "runs": 1, "tokens": 41000}, {"agent": "work_review", "runs": 1, "tokens": 12000}],
}
