"""The agent runs in flight in this process: which role is working on which ticket, since when, and in which slot.

Every run registers here when it starts and leaves when it ends, whoever started it (a pass, the Run button, the auto
loop). The pass planner reads it to know what is running, and the pages read it to show runs side by side.
The limits are the same pure rules the planner uses (`Limits.admit`), so a run that would go over them is refused here
even when two callers raced.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from pokepod.domain.shared.concurrency import Limits


@dataclass(frozen=True)
class RunInFlight:
    role: str
    key: str
    slot: int  # the lowest free number: a base port plus the slot gives each running app its own port
    started_at: float


class InFlight:
    def __init__(self):
        self._lock = threading.Lock()
        self._runs: list[RunInFlight] = []

    def begin(self, role: str, key: str, limits: Limits, now: float = 0.0) -> tuple[RunInFlight | None, str]:
        """Register a run if the limits allow it: (the run, "") or (None, why not)."""
        with self._lock:
            why = limits.admit(role, key, [(r.role, r.key) for r in self._runs])
            if why is not None:
                return None, why
            used = {r.slot for r in self._runs}
            run = RunInFlight(role, key, next(i for i in range(len(used) + 1) if i not in used), now)
            self._runs.append(run)
            return run, ""

    def end(self, run: RunInFlight) -> None:
        with self._lock:
            self._runs = [r for r in self._runs if r is not run]

    def running(self) -> list[RunInFlight]:
        with self._lock:
            return list(self._runs)

    def pairs(self) -> list[tuple[str, str]]:
        return [(r.role, r.key) for r in self.running()]


RUNS = InFlight()  # one per process: every run in it shares the machine
