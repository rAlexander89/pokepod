"""One scheduler for everything pokepod checks in the background.

A poller is plain bookkeeping with a name, an interval, a priority and a function. The scheduler owns the rest: when it is
due, a little spread so they do not fire together, one run of each at a time, waiting longer after a failure, and holding
back every poller of a group when one is told to slow down. Pollers call no model and take no agent's place, so they run
whether work is paused or not. Each runs on a thread of its own: a slow one delays nothing else.
"""

from __future__ import annotations

import random
import threading
from dataclasses import dataclass, field
from typing import Callable

from pokepod.application.maintenance import Maintenance

LONGEST_WAIT = 1800.0  # seconds: however often it has failed, it is tried at least this often
RATE_LIMITED = ("rate limit", "secondary rate", "abuse detection", "http 429")


@dataclass
class Poller:
    name: str
    label: str
    run: Callable[[], "str | None"]  # what it found, in a few words; raises when it could not look
    minutes: Callable[[], float]
    set_minutes: Callable[[int], None]
    enabled: Callable[[], bool]
    set_enabled: Callable[[bool], None]
    priority: int = 10  # lower starts first when several are due
    group: str = ""  # pollers that spend the same allowance, such as one GitHub token
    unavailable: Callable[[], str] = lambda: ""  # why it cannot run at all, in words; "" when it can


@dataclass
class State:
    last_run: float = 0.0
    last_ok: float = 0.0
    result: str = ""
    error: str = ""
    failures: int = 0
    next_run: float = 0.0
    running: bool = False


@dataclass
class Scheduler:
    clock: Callable[[], float]  # the application layer is given the time, never reads it
    spawn: Callable[[Callable[[], None]], None] = lambda work: threading.Thread(target=work, daemon=True).start()
    spread: Callable[[], float] = random.random  # 0..1: up to a tenth longer than the interval, never shorter
    pollers: dict[str, Poller] = field(default_factory=dict)
    states: dict[str, State] = field(default_factory=dict)
    holds: dict[str, float] = field(default_factory=dict)  # group -> not before
    _lock: threading.Lock = field(default_factory=threading.Lock)
    maintenance: Maintenance = field(default_factory=Maintenance)  # a hold on it (a reinstall) stops new runs and waits for those running

    def add(self, poller: Poller) -> None:
        if poller.name in self.pollers:
            raise ValueError(f"there is already a poller named {poller.name}")
        self.pollers[poller.name] = poller
        self.states[poller.name] = State()

    def tick(self) -> list[str]:
        """Start every poller that is due, the most urgent first. Returns the names started."""
        now, started = self.clock(), []
        if self.maintenance.held:
            return started
        for p in sorted(self.pollers.values(), key=lambda p: (p.priority, p.name)):
            s = self.states[p.name]
            if now < max(s.next_run, self.holds.get(p.group, 0.0) if p.group else 0.0):
                continue
            if _safe(p.enabled, False) and not _safe(p.unavailable, "") and self._begin(p.name):
                started.append(p.name)
                self.spawn(lambda p=p: self._run(p))
        return started

    def run_now(self, name: str) -> bool:
        """Run one at once, if it can run and is not running."""
        p = self.pollers.get(name)
        if p is None or _safe(p.unavailable, "") or not self._begin(name):
            return False
        self.spawn(lambda: self._run(p))
        return True

    def _begin(self, name: str) -> bool:
        with self._lock:
            if self.states[name].running:
                return False
            self.states[name].running = True
            return True

    def _run(self, p: Poller) -> None:
        s = self.states[p.name]
        try:
            with self.maintenance.working() as allowed:
                if not allowed:  # a hold began after it was due: it is not run, and is due again at the next tick
                    s.running = False
                    return
                found = p.run()
        except Exception as e:  # a poller that fails is reported and tried again; nothing else stops
            s.failures += 1
            s.error = str(e)[:300] or type(e).__name__
            wait = min(LONGEST_WAIT, self._interval(p) * 2 ** min(s.failures, 5))
            if p.group and any(sign in s.error.lower() for sign in RATE_LIMITED):
                self.holds[p.group] = self.clock() + max(300.0, wait)
        else:
            s.failures, s.error, s.result, s.last_ok = 0, "", str(found or ""), self.clock()
            wait = self._interval(p) * (1 + self.spread() / 10)
        finally:
            s.last_run = self.clock()
        s.next_run = s.last_run + wait
        s.running = False

    def _interval(self, p: Poller) -> float:
        return max(1.0, float(_safe(p.minutes, 5.0))) * 60

    def loop(self, stop: threading.Event, every: float = 5.0) -> None:
        while not stop.wait(every):
            self.tick()

    def rows(self) -> list[dict]:
        """Each poller as a page shows it."""
        out = []
        for p in sorted(self.pollers.values(), key=lambda p: (p.priority, p.name)):
            s = self.states[p.name]
            held = self.holds.get(p.group, 0.0) if p.group else 0.0
            out.append({"name": p.name, "label": p.label, "minutes": int(_safe(p.minutes, 5)), "on": bool(_safe(p.enabled, False)),
                        "why_not": _safe(p.unavailable, ""), "last_run": s.last_run, "last_ok": s.last_ok, "result": s.result,
                        "error": s.error, "next_run": max(s.next_run, held), "running": s.running, "group": p.group})
        return out


def _safe(call, otherwise):
    try:
        return call()
    except Exception:
        return otherwise
