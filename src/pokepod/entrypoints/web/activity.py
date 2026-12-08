"""The activity log and the one-at-a-time background runner behind the pages.

The use cases see only the ActivityLog and TaskRunner ports; this is what the web app gives them.
"""

from __future__ import annotations

import threading
import time
import traceback

from pokepod.application.harness.inflight import RUNS
from pokepod.entrypoints.web.pipeline import agent_name
from pokepod.entrypoints.web.text import log_entry

_lock = threading.Lock()
# "running", "ticket", "role" and "started_at" describe the oldest job still going: the pages that show one job read them.
# "jobs" is every job in flight.
_state: dict = {"running": None, "log": [], "last": None, "finished_at": 0, "started_at": 0,
                "ticket": "", "role": "", "limit": 1}
_jobs: list[dict] = []

# A pass starts its own runs (up to the limits) and counts them itself, so it is one job whatever it runs.
PASS_LABELS = ("one pass", "auto pass")


def log(msg: str) -> None:
    with _lock:
        _state["log"] = (_state["log"] + [f"{time.strftime('%H:%M:%S')}  {msg}"])[-30:]


def _kind(label: str, ticket: str) -> str:
    """"run": an agent on one ticket, which may go beside others. "pass": a pass over the board, which plans around what
    is running. "board": everything else (a Jira sync, a publish), which runs alone."""
    return "run" if ticket else "pass" if label in PASS_LABELS else "board"


def _in_flight_tickets() -> set[str]:
    """Tickets with an agent run going: started from a button, or by a pass."""
    return {j["ticket"] for j in _jobs if j["ticket"]} | {r.key for r in RUNS.running()}


def refusal(label: str, ticket: str = "", limit: int = 1) -> str | None:
    """Why this job may not start now, or None. Call with the lock held."""
    kind = _kind(label, ticket)
    if kind == "board" and (_jobs or RUNS.running()):
        return "another action is already running"
    if kind != "board" and any(j["kind"] == "board" for j in _jobs):
        return "another action is already running"
    if kind == "pass" and any(j["kind"] == "pass" for j in _jobs):
        return "a pass is already running"
    if kind == "run":
        if ticket in _in_flight_tickets():
            return f"a run is already going on {ticket}"
        n = len(_in_flight_tickets())
        if n >= limit:
            return f"{n} of {limit} runs in flight; start another when one finishes, or raise the limit in Settings"
    return None


def try_start(label: str, fn, ticket: str = "", role: str = "", limit: int = 1) -> str | None:
    """Run one job in the background. Returns None when it started, or why it did not.

    `limit` is how many agent runs may be in flight (the person's setting). Runs on different tickets go side by side up
    to it; a Jira sync or a publish runs alone. `ticket` and `role` say what the job is for (the job tile links to the
    ticket); the last job keeps them after it ends. An agent run is one line when it starts and one when it ends, which
    carries the string `fn` returned, if any."""
    with _lock:
        why = refusal(label, ticket, limit)
        if why:
            return why
        job = {"label": label, "ticket": ticket, "role": role, "started_at": time.time(), "kind": _kind(label, ticket)}
        _jobs.append(job)
        _state["limit"] = limit
        _show_oldest()
    log(f"{ticket}: {agent_name(role)} started" if ticket else f"started: {label}")

    def work():
        try:
            said = fn()
            with _lock:
                _state["last"] = f"{label}: done"
            if ticket:
                log(f"{ticket}: {agent_name(role)} finished {said or ''}".rstrip())
            else:
                log(f"finished: {label}")
        except Exception as e:  # shown on the page; the thread must not die silently
            with _lock:
                _state["last"] = f"{label}: failed: {e}"
            log(f"{ticket}: {agent_name(role)} failed: {e}" if ticket else f"failed: {label}: {e}")
            log(traceback.format_exc(limit=2).strip().splitlines()[-1])
        finally:
            with _lock:
                if job in _jobs:
                    _jobs.remove(job)
                _show_oldest()
                _state["finished_at"] = time.time()

    threading.Thread(target=work, daemon=True).start()
    return None


def start(label: str, fn, ticket: str = "", role: str = "", limit: int = 1) -> bool:
    """try_start, for a caller that only needs to know whether it started."""
    return try_start(label, fn, ticket, role, limit) is None


def _show_oldest() -> None:
    first = _jobs[0] if _jobs else None
    _state["running"] = first["label"] if first else None
    _state["ticket"], _state["role"] = (first["ticket"], first["role"]) if first else ("", "")
    _state["started_at"] = first["started_at"] if first else 0


def jobs() -> list[dict]:
    """Everything in flight: each job started here, and each agent run a pass started. {label, ticket, role, started_at,
    kind}. An entry made by setting `_state["running"]` alone (a test) counts as one job."""
    with _lock:
        out = [{k: j[k] for k in ("label", "ticket", "role", "started_at", "kind")} for j in _jobs]
        if not out and _state["running"]:
            out = [{"label": _state["running"], "ticket": _state["ticket"], "role": _state["role"],
                    "started_at": _state["started_at"], "kind": "run" if _state["ticket"] else "board"}]
    seen = {(j["ticket"], j["role"]) for j in out if j["ticket"]}
    for r in RUNS.running():
        if (r.key, r.role) not in seen:
            out.append({"label": f"{r.key} {r.role}", "ticket": r.key, "role": r.role, "started_at": r.started_at,
                        "kind": "run"})
    return out


def snapshot(limit: int | None = None) -> dict:
    """What is going on now. `jobs` lists every job in flight; `in_flight` and `limit` are the runs going and the most
    allowed; `full` says no further run may start. `running`, `ticket`, `role` and `started_at` are the oldest job's."""
    flight = jobs()
    with _lock:
        limit = _state["limit"] if limit is None else limit
        runs = len([j for j in flight if j["kind"] == "run"])
        return {"running": _state["running"], "last": _state["last"], "log": list(_state["log"]),
                "entries": [log_entry(line) for line in _state["log"]],
                "finished_at": _state["finished_at"], "ticket": _state["ticket"], "role": _state["role"],
                "started_at": _state["started_at"] if _state["running"] else 0,
                "jobs": flight, "in_flight": runs, "limit": limit,
                "full": runs >= limit or any(j["kind"] == "board" for j in flight)}


class Activity:
    """ActivityLog and TaskRunner over the functions above."""

    def log(self, message: str) -> None:
        log(message)

    def start(self, label: str, work) -> bool:
        return start(label, work)

    def busy(self) -> bool:
        """True while anything but a single agent run is going: a run alone does not stop a pass from planning around it."""
        with _lock:
            return any(j["kind"] != "run" for j in _jobs) or (not _jobs and bool(_state["running"]))
