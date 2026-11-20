"""A record of one operation as it happens: its steps, and the requests each step sent and the responses it got.

The page shows it live. It holds no secret: a call records a method, a path, the request body the plugin chose to
show, the status, how long it took and a short summary of the answer. It lives in memory, one at a time (the latest).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class Call:
    method: str
    path: str
    request: str = ""  # the body sent, as the plugin chose to show it
    status: int | None = None
    reason: str = ""
    ms: int = 0
    summary: str = ""  # what came back, in a line
    error: str = ""


@dataclass
class TrailStep:
    name: str
    state: str = "waiting"  # waiting, running, success, failed
    note: str = ""
    calls: list[Call] = field(default_factory=list)


class Trail:
    def __init__(self, title: str, names: list[str], clock: Callable[[], float]):
        self._lock = threading.Lock()
        self._clock = clock
        self.title = title
        self.steps = [TrailStep(n) for n in names]
        self.state = "running"  # running, success, failed
        self.error = ""
        self.started = clock()
        self.finished: float | None = None

    def _step(self, name: str) -> TrailStep:
        return next(s for s in self.steps if s.name == name)

    def start(self, name: str) -> None:
        with self._lock:
            self._step(name).state = "running"

    def done(self, name: str, note: str = "") -> None:
        with self._lock:
            step = self._step(name)
            step.state, step.note = "success", note

    def fail(self, name: str, error: str) -> None:
        with self._lock:
            step = self._step(name)
            step.state, step.note = "failed", error

    def call(self, event: dict) -> None:
        """A plugin reported a request and its answer. It belongs to the step that is running."""
        with self._lock:
            running = next((s for s in self.steps if s.state == "running"), None)
            if running is None:
                return
            running.calls.append(Call(**{k: v for k, v in event.items() if k in Call.__dataclass_fields__}))

    def finish(self, ok: bool, error: str = "") -> None:
        with self._lock:
            self.state, self.error, self.finished = ("success" if ok else "failed"), error, self._clock()

    @property
    def running(self) -> bool:
        return self.state == "running"

    @property
    def seconds(self) -> int:
        with self._lock:
            return int((self.finished or self._clock()) - self.started)

    def snapshot(self) -> dict:
        """A copy for the page, safe to read while the operation runs."""
        with self._lock:
            return {"title": self.title, "state": self.state, "error": self.error,
                    "seconds": int((self.finished or self._clock()) - self.started),
                    "steps": [{"name": s.name, "state": s.state, "note": s.note,
                               "calls": [dict(vars(c)) for c in s.calls]} for s in self.steps]}


class OperationLog:
    """The latest operation, shared by every request."""

    def __init__(self, clock: Callable[[], float]):
        self._clock = clock
        self.latest: Trail | None = None

    def begin(self, title: str, names: list[str]) -> Trail:
        self.latest = Trail(title, names, self._clock)
        return self.latest

    def refused(self, title: str, reason: str) -> Trail:
        """An operation that never started: shown as one failed step, so the user sees why nothing happened."""
        trail = self.begin(title, ["Check"])
        trail.fail("Check", reason)
        trail.finish(False, reason)
        return trail

    def snapshot(self) -> dict | None:
        return self.latest.snapshot() if self.latest is not None else None
