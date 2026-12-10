"""Evals a person runs in their own Pocket Pod: a dataset of cases, runs of the agents on those cases, and what they show.

A case is a task with a way to tell if it was done: the text, the commit to start from, and a test command (or "judge" when
there is none). A result is one run of one case under one variant: which roles had their prompt changed, which model, and
what came of it. Two variants are compared on the same cases.

Nothing here is shared unless the person says so, and `public` is the only thing that builds what is shared. It holds
numbers and words from the lists in this file: no case text, no prompt text, no file names, no variant names a person
typed. A prompt that was changed is reported as "changed", never as its text.
"""

from __future__ import annotations

import re

from pokepod.domain.execution import prediction

ROLES = ("intake", "product", "staff", "dev", "qa_planner", "qa", "retro")
CHECKS = ("tests", "judge")
NATURES = tuple(prediction.NATURES)
REPORTS = ("followed", "better_way", "found_bug", "disagreed")  # Dev's overall word; the same as worklog.OVERALL (a test says so)
MIN_RUNS = 3  # fewer runs of a variant than this say little: a model's answer varies from run to run
MAX_RESULTS = 100  # in one shared record: the most the server takes in one post
MAX_TOKENS = 10 ** 10


class EvalError(ValueError):
    """A case or result that cannot be accepted. The message says why."""


def _hidden(hidden: dict | None) -> dict:
    """Test files the agent never sees: copied in from a later commit after it has finished, then the test command runs."""
    if not hidden:
        return {}
    files = hidden.get("files")
    if not str(hidden.get("commit", "")).strip() or not isinstance(files, list) or not files:
        raise EvalError("hidden tests need a commit and a list of files")
    for name in files:
        if not isinstance(name, str) or not name or name.startswith("/") or ".." in name.split("/"):
            raise EvalError(f"not a path inside the repo: {name!r}")
    return {"commit": str(hidden["commit"]).strip(), "files": list(files)}


def case(title: str, brief: str, start: str, check: str, test_cmd: str = "", nature: str = "other",
         hidden: dict | None = None) -> dict:
    title, brief, start, test_cmd = title.strip(), brief.strip(), start.strip(), test_cmd.strip()
    if not title or not brief:
        raise EvalError("a case needs a title and the task text")
    if not start:
        raise EvalError("a case needs the commit to start from")
    if check not in CHECKS:
        raise EvalError(f"check must be one of: {', '.join(CHECKS)}")
    if check == "tests" and not test_cmd:
        raise EvalError("a case checked by tests needs the test command")
    if nature not in NATURES:
        nature = "other"
    return {"title": title[:200], "brief": brief[:20000], "start": start, "check": check, "test_cmd": test_cmd[:500],
            "nature": nature, "hidden": _hidden(hidden)}


_REPORT = re.compile(r"(?im)^\W*outcome:\s*(" + "|".join(REPORTS) + r")\b")


def parse_report(final: dict | None) -> str:
    """How Dev says its run went against the task: the last "Outcome: followed|better_way|found_bug|disagreed" line of its
    closing message, or "" when it gave none. A replay has no plan, so this is Dev's overall word and nothing more."""
    found = _REPORT.findall(str((final or {}).get("result") or ""))
    return found[-1].lower() if found else ""


def result(*, case_id: int, variant: str, model: str, changed_roles: list[str], passed: bool | None, tokens: dict,
           seconds: float, plan_steps: int = 0, steps_not_needed: int = 0, report: str = "") -> dict:
    """One run. `passed` is None when nothing checked it (a judge that was not asked yet)."""
    if not variant.strip():
        raise EvalError("a result needs a variant name")
    bad = [r for r in changed_roles if r not in ROLES]
    if bad:
        raise EvalError(f"not agents: {', '.join(bad)}")
    counts = {}
    for kind in prediction.KINDS:
        value = tokens.get(kind, 0)
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= MAX_TOKENS:
            raise EvalError(f"tokens.{kind} must be a whole number")
        counts[kind] = value
    for name, value in (("plan_steps", plan_steps), ("steps_not_needed", steps_not_needed)):
        if not isinstance(value, int) or value < 0:
            raise EvalError(f"{name} must be a whole number")
    if steps_not_needed > plan_steps:
        raise EvalError("more steps not needed than planned")
    if report and report not in REPORTS:
        raise EvalError(f"report must be one of: {', '.join(REPORTS)}")
    return {"case_id": case_id, "variant": variant.strip()[:60], "model": model, "changed_roles": sorted(set(changed_roles)),
            "passed": passed, "tokens": counts, "seconds": max(0.0, float(seconds)), "plan_steps": plan_steps,
            "steps_not_needed": steps_not_needed, "report": report}


def spent(tokens: dict) -> int:
    """What the run cost, in the same measure the predictions use (cache reads are kept beside it, not in it)."""
    return sum(tokens.get(k, 0) for k in prediction.COUNTED)


def compare(results: list[dict]) -> list[dict]:
    """One row per variant, over the runs it has: pass rate, mean tokens, and whether there are enough runs to say anything.

    A run nothing checked counts toward the tokens but not the pass rate."""
    by: dict[str, list[dict]] = {}
    for r in results:
        by.setdefault(r["variant"], []).append(r)
    rows = []
    for name, runs in by.items():
        checked = [r for r in runs if r["passed"] is not None]
        rows.append({
            "variant": name, "runs": len(runs), "checked": len(checked),
            "pass_rate": (sum(1 for r in checked if r["passed"]) / len(checked)) if checked else None,
            "reports": {k: sum(1 for r in runs if r.get("report") == k) for k in REPORTS},
            "mean_tokens": round(sum(spent(r["tokens"]) for r in runs) / len(runs)),
            "mean_seconds": round(sum(r["seconds"] for r in runs) / len(runs), 1),
            "enough": len(checked) >= MIN_RUNS,
        })
    return sorted(rows, key=lambda r: (r["pass_rate"] is None, -(r["pass_rate"] or 0), r["mean_tokens"]))


def same_cases(results: list[dict], a: str, b: str) -> list[int]:
    """The cases both variants ran: only these can be compared fairly."""
    ran = {v: {r["case_id"] for r in results if r["variant"] == v} for v in (a, b)}
    return sorted(ran[a] & ran[b])


def public(results: list[dict], natures: dict[int, str]) -> dict:
    """What sharing sends for a set of runs. Variant names, case ids and every piece of text stay on this machine."""
    if not results:
        raise EvalError("nothing to share")
    chosen = results[:MAX_RESULTS]
    runs = []
    for r in chosen:
        nature = natures.get(r["case_id"], "other")
        runs.append({
            "nature": nature if nature in NATURES else "other",
            "model": r["model"] if r["model"] in prediction.MODELS else "other",
            "changed_roles": [x for x in r["changed_roles"] if x in ROLES],
            "passed": r["passed"],
            "tokens": {k: r["tokens"].get(k, 0) for k in prediction.KINDS},
            "plan_steps": r["plan_steps"], "steps_not_needed": r["steps_not_needed"],
        })
    return {"schema": 3, "runs": runs}
