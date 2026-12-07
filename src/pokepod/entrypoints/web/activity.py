"""The activity log and the one-at-a-time background runner behind the pages.

The use cases see only the ActivityLog and TaskRunner ports; this is what the web app gives them.
"""

from __future__ import annotations

import threading
import time
import traceback

_lock = threading.Lock()
_state: dict = {"running": None, "log": [], "last": None, "finished_at": 0, "started_at": 0,
          "ticket": "", "role": ""}


def log(msg: str) -> None:
    with _lock:
        _state["log"] = (_state["log"] + [f"{time.strftime('%H:%M:%S')}  {msg}"])[-30:]


def start(label: str, fn, ticket: str = "", role: str = "") -> bool:
    """Run one action at a time in the background. Returns False if one is already running. `ticket` and `role` say
    what the job is for (the job tile links to the ticket); the last job keeps them after it ends."""
    with _lock:
        if _state["running"]:
            return False
        _state["running"] = label
        _state["started_at"] = time.time()
        _state["ticket"], _state["role"] = ticket, role
    log(f"started: {label}")

    def work():
        try:
            fn()
            with _lock:
                _state["last"] = f"{label}: done"
            log(f"finished: {label}")
        except Exception as e:  # shown on the page; the thread must not die silently
            with _lock:
                _state["last"] = f"{label}: failed: {e}"
            log(f"failed: {label}: {e}")
            log(traceback.format_exc(limit=2).strip().splitlines()[-1])
        finally:
            with _lock:
                _state["running"] = None
                _state["finished_at"] = time.time()

    threading.Thread(target=work, daemon=True).start()
    return True


def snapshot() -> dict:
    with _lock:
        return {"running": _state["running"], "last": _state["last"], "log": list(_state["log"]),
                "finished_at": _state["finished_at"], "ticket": _state["ticket"], "role": _state["role"], "started_at": _state["started_at"] if _state["running"] else 0}


class Activity:
    """ActivityLog and TaskRunner over the functions above."""

    def log(self, message: str) -> None:
        log(message)

    def start(self, label: str, work) -> bool:
        return start(label, work)

    def busy(self) -> bool:
        with _lock:
            return bool(_state["running"])
