"""The PokeRun card of a ticket page: the plan (what is merged, what runs, what counts as a pass), whether it waits for
the person, and how each command of the last run ended."""

from __future__ import annotations

from pokepod.domain.delivery import pokerun
from pokepod.domain.execution.command_policy import entries_to_text
from pokepod.domain.shared import browser as browser_rules
from pokepod.entrypoints.web.viewmodels.status import duration_text

WONT = ("Nothing is pushed, and your main and your own checkout are not touched.",
        "The configured test command runs as your user, with your environment and network, as it always has.",
        "A command you add or change runs without a shell, in a sandbox on macOS: no network unless you mark it "
        "[network], and no writing outside the PokeRun checkout.")
AFTER_QA = ("qa_approved", "ready_to_dispatch", "dispatched", "done")


def _how(check: dict) -> str:
    if check["kind"] == "browser":
        who = "the pages QA checked" if check["source"] == pokerun.FROM_QA else "pages set by you"
        return f"before and after on desktop, tablet, mobile and narrow: {who}"
    if check["source"] == pokerun.CONFIGURED:
        return "your configured test command"
    return "added by you, " + ("may use the network" if check["network"] else "no network")


def _ran(run: dict) -> dict:
    ok = run["exit_code"] == 0
    if run.get("skipped"):
        return {"text": "skipped", "state": "warn", "output": (run["output"] or "").strip()}
    outcome = "passed" if ok else "timed out" if run["timed_out"] else f"failed, exit {run['exit_code']}"
    seconds = run["duration_s"]
    took = duration_text(int(seconds)) if seconds >= 1 else "under 1 s"
    return {"text": f"{outcome} · {took}", "state": "good" if ok else "bad", "output": (run["output"] or "").strip()}


def _rows(plan: dict, result: dict | None) -> list[dict]:
    """The plan's commands, each beside how it ended when `result` is a run of this very plan."""
    runs = result["runs"] if result else []
    rows = []
    for i, check in enumerate(plan["checks"]):
        ran = _ran(runs[i]) if i < len(runs) else None
        if ran is None and result:
            ran = {"text": "not run", "state": "neutral", "output": ""}
        command = (check["command"] if check["kind"] == "command" else
                   "browser check: " + ", ".join(browser_rules.target_line(t) for t in check["targets"]))
        rows.append({"command": command, "how": _how(check), "limit": duration_text(check["timeout"]), "ran": ran})
    return rows


def pokerun_card(s, settings, key: str, stage: str | None) -> dict | None:
    """None when there is nothing to show: before QA approved, with no run yet."""
    if not settings.repos or stage is None:
        return None
    try:
        service = s.integration(settings)
        result = service.result(key)
        waiting = stage == "qa_approved"
        plan = service.plan(key, settings.test_cmd) if waiting else None
        if plan is None:
            if result is None or stage not in AFTER_QA:
                return None
            plan, waiting = result["plan"], False
        approved = service.approved_plan(key) if waiting else None
    except (RuntimeError, OSError):
        return None
    flagged = bool(s.tickets.get(key).flags)
    approval = settings.pokerun_approval and waiting
    state = pokerun.state(approved and approved["plan"], plan) if approval else ""
    # a run of the plan on screen goes beside its commands; a run of an older plan is listed on its own
    same = bool(result) and pokerun.fingerprint(result["plan"]) == pokerun.fingerprint(plan)
    layered = [{"key": x["key"], "commit": x["commit"][:8], "included": True} for x in plan["layered"]]
    if approval:
        layered += [{"key": k, "commit": "", "included": False} for k in plan["left_out"]]
    commands, seen = pokerun.commands_of(plan), pokerun.browser_of(plan)
    return {
        "explain": pokerun.EXPLAIN, "criteria": pokerun.criteria(plan), "needs": pokerun.needs(plan), "wont": list(WONT),
        "browser": "\n".join(browser_rules.target_line(t) for t in seen["targets"]) if seen else "",
        "can_browse": bool(settings.app_cmd),
        "head": plan["head"][:8], "base": plan["base"]["commit"][:8], "base_name": plan["base"]["ref"],
        "layered": layered, "edited": plan["edited"], "rows": _rows(plan, result if same else None),
        "state": state, "waits": state in ("needed", "stale") and not flagged,
        "changes": pokerun.changes(approved["plan"], plan) if state == "stale" else [],
        "can_edit": approval, "flagged": flagged, "automatic": waiting and not settings.pokerun_approval,
        "seen": pokerun.fingerprint(plan),
        "text": entries_to_text([{"pattern": c["command"], "network": c["network"] and c["source"] == pokerun.YOURS}
                                 for c in commands]),
        "timeout": commands[0]["timeout"] if commands else pokerun.TIMEOUT,
        "result": None if not result else {
            "ok": result["ok"], "message": "" if result["runs"] else result["message"],  # a collision: no command ran
            "skipped": result["skipped"], "head": result["plan"]["head"][:8],
            "rows": [] if same else [{"command": r["command"], "ran": _ran(r)} for r in result["runs"]]},
    }
