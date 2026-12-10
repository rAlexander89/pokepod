"""What was planned, what was done, and whether it was worth it. Pure.

Planners record the plan as steps, Dev records what it did against them, the QA planner records what to check and QA how
each check went, and after the merge a review agent judges the lot. Each is a note on the ticket (JSON); the newest of
its kind counts. `summarize` turns many tickets' notes into the numbers that show over-planning.
"""

from __future__ import annotations

import json

PLAN, WORK, QA_PLAN, QA_RESULTS, REVIEW = "plan_steps", "work_log", "qa_plan", "qa_results", "work_review"
NO_RECORD = "dev_no_record"  # the harness's note: a Dev run ended and the work was not recorded
NOTES = (PLAN, WORK, QA_PLAN, QA_RESULTS, REVIEW)

CATEGORIES = {
    "infra": "Infrastructure, build and deploy", "api": "API and interfaces", "data": "Database and data",
    "logic": "Business logic", "helpers": "Helper functions", "ui": "Screens and styling",
    "state": "Front-end and component state", "tests": "Tests", "docs": "Documentation",
    "investigation": "Investigation",
}
DONE = ("done", "changed", "not_needed", "added", "disagreed", "disagreed_done")  # added: work no step asked for
# disagreed: Dev did not do the step because it thought the plan was wrong. disagreed_done: it did the step anyway.
DISAGREED = ("disagreed", "disagreed_done")
NEEDS_WHY = ("changed", "not_needed", "added", "disagreed", "disagreed_done")  # a step that went as planned needs no reason
OVERALL = {"followed": "Followed the plan", "better_way": "Found a better way", "found_bug": "Found a hidden bug or surprise",
           "disagreed": "Disagreed with the plan"}
QA_OUTCOMES = ("passed", "failed", "not_run")
VERDICTS = {"right_sized": "About right", "too_big": "Bigger than needed", "too_small": "Missed something",
            "shortcut": "Dev found a shorter way"}
JUDGEMENTS = ("needed", "not_needed", "wrong")
QA_VERDICTS = ("useful", "too_big", "missed_something", "none")
MAX_ITEMS = 25


def _text(value, name: str, limit: int = 300, required: bool = True) -> str:
    out = " ".join(str(value or "").split())[:limit]
    if required and not out:
        raise ValueError(f"not recorded: every entry needs {name}")
    return out


def _one_of(value, allowed, name: str) -> str:
    if value not in allowed:
        raise ValueError(f"not recorded: {name} must be one of {', '.join(allowed)}")
    return value


def _items(value, name: str) -> list[dict]:
    if not isinstance(value, list) or not value or not all(isinstance(i, dict) for i in value):
        raise ValueError(f"not recorded: give {name} as a list with at least one entry")
    if len(value) > MAX_ITEMS:
        raise ValueError(f"not recorded: keep {name} to {MAX_ITEMS} entries; group the small ones")
    return value


def _files(value) -> list[str]:
    return [str(f)[:200] for f in (value or [])][:30]


def _number(value, count: int, name: str, zero: bool = False) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not (0 if zero else 1) <= value <= count:
        raise ValueError(f"not recorded: {name} must be a number from {0 if zero else 1} to {count}")
    return value


def plan(steps) -> dict:
    return {"steps": [{"category": _one_of(s.get("category"), CATEGORIES, "category"), "what": _text(s.get("what"), "what"),
                       "files": _files(s.get("files"))} for s in _items(steps, "steps")]}


def work(steps, planned: dict | None, note: str = "", overall: str = "", previous: dict | None = None) -> dict:
    """Dev's account. Every planned step must be answered, and step 0 is work the plan did not ask for.

    `overall` says in one word how the work went against the plan (OVERALL). A step that did not go as planned says why.
    `previous` is the record of the earlier round, when this is a rework: the note then says what changed since."""
    count = len((planned or {}).get("steps", []))
    out = []
    for s in _items(steps, "steps"):
        number = _number(s.get("step", 0), count, "step", zero=True)
        outcome = _one_of(s.get("outcome"), DONE, "outcome")
        if (number == 0) != (outcome == "added"):
            raise ValueError("not recorded: use step 0 with outcome 'added' for work the plan did not ask for, and a "
                             "plan step's number with done, changed, not_needed, disagreed or disagreed_done")
        category = s.get("category") if number == 0 else planned["steps"][number - 1]["category"]
        out.append({"step": number, "outcome": outcome, "category": _one_of(category, CATEGORIES, "category"),
                    "what": _text(s.get("what"), "what"), "files": _files(s.get("files")),
                    "why": _text(s.get("why"), "why (one line: the reason this step did not go as planned)",
                                 required=outcome in NEEDS_WHY)})
    missing = sorted(set(range(1, count + 1)) - {s["step"] for s in out})
    if missing:
        raise ValueError(f"not recorded: say what happened to plan step {', '.join(map(str, missing))} too")
    overall = _one_of(overall, OVERALL, "overall")
    outcomes = {s["outcome"] for s in out}
    if outcomes & set(DISAGREED) and overall != "disagreed":
        raise ValueError("not recorded: a step marked disagreed means the overall outcome is 'disagreed'")
    if overall == "disagreed" and not outcomes & set(DISAGREED):
        raise ValueError("not recorded: overall 'disagreed' needs the step you disagreed with, marked disagreed or disagreed_done")
    if overall == "followed" and outcomes & {"changed", "added"}:
        raise ValueError("not recorded: 'followed' fits only work with no changed or added step; use better_way or found_bug")
    note = _text(note, "note", 1000, required=False)
    if previous and not note:
        raise ValueError("not recorded: this is a rework, so the note says what changed since your last record")
    return {"steps": out, "note": note, "overall": overall,
            **({"previous": {"overall": previous.get("overall", ""), "head": previous.get("head", "")}} if previous else {})}


def material(log: dict | None) -> list[dict]:
    """The steps Dev did not do because it disagreed with them: worth a person's look before the work goes on."""
    return [s for s in (log or {}).get("steps", []) if s["outcome"] == "disagreed"]


def comment(log: dict) -> str:
    """The one comment Dev's record leaves on the ticket's internal pull request: what it did against the plan and why."""
    lines = [f"Dev note: {OVERALL[log['overall']]}."]
    if log.get("previous"):
        was = OVERALL.get(log["previous"].get("overall"), "recorded")
        lines.append(f"Rework. The last note said: {was}"
                     + (f" (at {log['previous']['head'][:8]})" if log["previous"].get("head") else "") + ".")
    if log.get("note"):
        lines.append(log["note"])
    for s in log["steps"]:
        label = f"Step {s['step']}" if s["step"] else "Not in the plan"
        words = {"done": "done", "changed": "done differently", "not_needed": "not needed", "added": "added",
                 "disagreed": "disagreed, not done", "disagreed_done": "disagreed, done anyway"}[s["outcome"]]
        reason = f" Why: {s['why']}" if s.get("why") else ""
        lines.append(f"- {label} ({words}): {s['what']}.{reason}")
    return "\n".join(lines)


def agreement(found: dict) -> dict | None:
    """How far the work reviewer's judgement of each plan step matches what Dev said of it. None until both exist.

    Dev's `not_needed` or `disagreed` against the review's `not_needed` or `wrong` is agreement; Dev saying a step was done as
    planned that the review calls not needed is the case the numbers are for: the plan was bigger than the work and Dev did not say."""
    did, judged = found.get(WORK), found.get(REVIEW)
    if not did or not judged or not judged.get("steps"):
        return None
    said = {s["step"]: s["outcome"] for s in did["steps"] if s["step"]}
    pairs = [(said[j["step"]], j["judgement"]) for j in judged["steps"] if j["step"] in said]
    flagged = ("not_needed", "disagreed")
    agree = sum((d in flagged) == (j != "needed") for d, j in pairs)
    return {"compared": len(pairs), "agreed": agree,
            "dev_missed": sum(d not in flagged and j != "needed" for d, j in pairs),
            "dev_overcalled": sum(d in flagged and j == "needed" for d, j in pairs)}


def qa_plan(checks, note: str = "") -> dict:
    return {"checks": [{"category": _one_of(c.get("category"), CATEGORIES, "category"), "what": _text(c.get("what"), "what"),
                        "how": _text(c.get("how"), "how", 600)} for c in _items(checks, "checks")],
            "note": _text(note, "note", 1000, required=False)}


def qa_results(results, planned: dict) -> dict:
    count = len(planned["checks"])
    out = [{"check": _number(r.get("check"), count, "check", zero=True), "outcome": _one_of(r.get("outcome"), QA_OUTCOMES, "outcome"),
            "what": _text(r.get("what"), "what", required=False)} for r in _items(results, "results")]
    missing = sorted(set(range(1, count + 1)) - {r["check"] for r in out})
    if missing:
        raise ValueError(f"not recorded: give a result for check {', '.join(map(str, missing))} too (not_run is a result)")
    return {"results": out}


def review(verdict: str, summary: str, steps=None, missed=None, qa_verdict: str = "none", planned: dict | None = None) -> dict:
    count = len((planned or {}).get("steps", []))
    judged = [{"step": _number(s.get("step"), count, "step"), "judgement": _one_of(s.get("judgement"), JUDGEMENTS, "judgement"),
               "why": _text(s.get("why"), "why", required=False)} for s in (steps or [])]
    return {"verdict": _one_of(verdict, VERDICTS, "verdict"), "summary": _text(summary, "summary", 1000), "steps": judged,
            "missed": [_text(m, "missed", required=False) for m in (missed or [])][:MAX_ITEMS],
            "qa_plan": _one_of(qa_verdict, QA_VERDICTS, "qa_verdict")}


def latest(history) -> dict:
    """The newest record of each kind, from a ticket's events (oldest first): {note kind: data}."""
    found: dict = {}
    for e in history:
        if e.kind in NOTES:
            try:
                data = json.loads(e.detail or "")
            except ValueError:
                continue
            if isinstance(data, dict):
                found[e.kind] = data
    return found


def encode(data: dict) -> str:
    return json.dumps(data, sort_keys=True)


def since_stage(history, stage: str) -> list:
    """The events from the ticket's latest arrival at `stage` on; all of them if it never arrived."""
    events = list(history)
    at = max((i for i, e in enumerate(events) if e.kind == "stage" and e.to_value == stage), default=0)
    return events[at:]


def _numbered(items: list[dict], line) -> str:
    return "\n".join(f"{n}. [{i['category']}] {line(i)}" for n, i in enumerate(items, 1))


def brief(role: str, history, runs=()) -> str:
    """What this agent is told about the plan, the work and the test plan. `runs` are (role, failed) pairs."""
    found = latest(history)
    planned = found.get(PLAN)
    steps = "" if not planned else "\n\nThe plan's steps:\n" + _numbered(planned["steps"], lambda s: s["what"])
    did = found.get(WORK)
    work_text = "" if not did else "\n\nWhat Dev says it did" + (
        f" ({OVERALL[did['overall']].lower()})" if did.get("overall") in OVERALL else "") + ":\n" + "\n".join(
        f"- step {s['step']} ({s['outcome']}): {s['what']}" if s["step"] else f"- added, not planned: {s['what']}"
        for s in did["steps"]) + (f"\nDev's note: {did['note']}" if did.get("note") else "")
    checks = found.get(QA_PLAN)
    if role == "dev":
        again = found.get(WORK)
        return steps + ("\n\nBefore you move the ticket to review, call record_work once: what happened to every plan step "
                        "(done, changed, not_needed, disagreed or disagreed_done, each with a one-line why), anything you "
                        "added as step 0, and the overall outcome: followed, better_way, found_bug or disagreed. It becomes "
                        "the comment on the pull request. Say so when a step was not needed, you found a shorter way, you "
                        "found a bug, or you think the plan is wrong." + (
                            f" This is a rework: your last record said '{OVERALL.get(again.get('overall'), 'nothing')}'. "
                            "Say in the note what changed since." if again else "")
                        + ("\n\nYour last run ended without record_work. Call it before you stop."
                           if any(e.kind == NO_RECORD for e in since_stage(history, "in_dev")) else ""))
    if role == "qa_planner":
        return steps + work_text
    if role == "qa" and checks and latest(since_stage(history, "ready_for_qa")).get(QA_PLAN):
        return ("\n\nThe QA planner's checks. Run these; add one only if the change plainly needs it:\n"
                + _numbered(checks["checks"], lambda c: f"{c['what']} How: {c['how']}")
                + "\n\nBefore you approve or send back, call record_qa_results with a result for each check.")
    if role == "retro":
        results = found.get(QA_RESULTS, {}).get("results", [])
        qa_text = "" if not checks else "\n\nThe QA plan and results:\n" + _numbered(
            checks["checks"], lambda c: c["what"]) + "\nResults: " + (
            ", ".join(f"{r['check']}={r['outcome']}" for r in results) or "none recorded")
        count: dict[str, int] = {}
        for name, _ in runs:
            count[name] = count.get(name, 0) + 1
        head = f"\n\nThe branch was at commit {did['head']} when Dev finished." if did and did.get("head") else ""
        return (steps or "\n\nNo plan steps were recorded.") + work_text + qa_text + head + (
            "\n\nRuns by agent: " + (", ".join(f"{n} {c}" for n, c in sorted(count.items())) or "none") + ".")
    return ""


# the agents a shared record may name, and the order they work in
SHARED_AGENTS = ("intake", "product", "staff", "estimator", "dev", "pr_review", "perf_review", "performance", "qa_planner",
                 "qa", "pr_agent", "work_review", "triage")
PLANNERS = ("intake", "product", "staff")
# a count's name in a shared record starts with who it came from
SHARED_COUNTS = {"planner_planned": "planned", "dev_done": "done", "dev_changed": "changed", "dev_not_needed": "not_needed",
                 "dev_added": "added", "review_not_needed": "judged_not_needed"}


def public(found: dict, used: dict | None = None) -> dict:
    """What may be shared about one ticket's records: counts, and words from the lists above. No `what`, `why`, `how`,
    file name or note is read. `used` is {agent: (runs, tokens)}."""
    totals = summarize([found])
    judged = found.get(REVIEW) or {}
    by = (found.get(PLAN) or {}).get("by")
    qa = totals["qa"]
    return {
        "plan_by": by if by in PLANNERS else None,
        "kinds": [{"kind": c["id"], **{name: c[key] for name, key in SHARED_COUNTS.items()}} for c in totals["categories"]],
        "review_verdict": judged.get("verdict") if judged.get("verdict") in VERDICTS else None,
        "qa": {"planner_checks": qa["checks"], "qa_passed": qa["passed"], "qa_failed": qa["failed"],
               "qa_not_run": qa["not_run"],
               "review_verdict": judged.get("qa_plan") if judged.get("qa_plan") in QA_VERDICTS else "none"},
        "agents": [{"agent": name, "runs": int(used[name][0]), "tokens": int(used[name][1])}
                   for name in SHARED_AGENTS if name in (used or {})],
    }


def summarize(records: list[dict]) -> dict:
    """The numbers over many tickets, each given as `latest` of its history."""
    categories = {c: {"planned": 0, "done": 0, "changed": 0, "not_needed": 0, "added": 0, "disagreed": 0,
                      "disagreed_done": 0, "judged_not_needed": 0} for c in CATEGORIES}
    overall = dict.fromkeys(OVERALL, 0)
    agreed = {"compared": 0, "agreed": 0, "dev_missed": 0, "dev_overcalled": 0}
    verdicts = dict.fromkeys(VERDICTS, 0)
    qa = {"tickets": 0, "checks": 0, "passed": 0, "failed": 0, "not_run": 0, "verdicts": dict.fromkeys(QA_VERDICTS, 0)}
    planned_tickets = logged = 0
    for r in records:
        steps = r.get(PLAN, {}).get("steps", [])
        planned_tickets += bool(steps)
        for s in steps:
            categories[s["category"]]["planned"] += 1
        logged += bool(r.get(WORK))
        if r.get(WORK, {}).get("overall") in OVERALL:
            overall[r[WORK]["overall"]] += 1
        for name, value in (agreement(r) or {}).items():
            agreed[name] += value
        for s in r.get(WORK, {}).get("steps", []):
            categories[s["category"]][s["outcome"]] += 1
        judged = r.get(REVIEW)
        if judged:
            verdicts[judged["verdict"]] += 1
            qa["verdicts"][judged["qa_plan"]] += 1
            for s in judged["steps"]:
                if s["judgement"] != "needed" and s["step"] <= len(steps):
                    categories[steps[s["step"] - 1]["category"]]["judged_not_needed"] += 1
        checks = r.get(QA_PLAN, {}).get("checks", [])
        qa["tickets"] += bool(checks)
        qa["checks"] += len(checks)
        for result in r.get(QA_RESULTS, {}).get("results", []):
            qa[result["outcome"]] += 1
    return {"categories": [{"id": c, "name": CATEGORIES[c], **n} for c, n in categories.items()
                           if any(n.values())],
            "verdicts": verdicts, "qa": qa, "planned_tickets": planned_tickets, "logged_tickets": logged,
            "overall": overall, "agreement": agreed,
            "reviewed_tickets": sum(verdicts.values())}
