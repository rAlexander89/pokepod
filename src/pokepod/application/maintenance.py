"""A gate for the background writers, so the database can be rebuilt without a cycle or a poller writing into it.

Background work asks `working()` before it touches the database: while a hold is in force the answer is no, and work that
had already begun is waited for. A hold gives up (and lets work carry on) when what is running does not finish in time.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager


class Busy(Exception):
    """Background work did not finish in time, so nothing was held."""


class Maintenance:
    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._held = False
        self._busy = 0

    @property
    def held(self) -> bool:
        with self._cv:
            return self._held

    @contextmanager
    def working(self):
        """Yields True when the work may go ahead, False while a hold is in force (then it should skip this pass)."""
        with self._cv:
            allowed = not self._held
            if allowed:
                self._busy += 1
        try:
            yield allowed
        finally:
            if allowed:
                with self._cv:
                    self._busy -= 1
                    self._cv.notify_all()

    def freeze(self, wait: float = 30.0) -> None:
        """Stop background work and keep it stopped until the process ends: an update moves the code under a running server, and
        work must not go on across old code and a new database. Raises Busy (and holds nothing) if running work does not finish."""
        with self._cv:
            if self._held:
                return
            self._held = True
            if not self._cv.wait_for(lambda: self._busy == 0, timeout=wait):
                self._held = False
                self._cv.notify_all()
                raise Busy("background work is still running")

    @contextmanager
    def hold(self, wait: float = 60.0):
        """Stop new background work and wait for what is running. Raises Busy (and holds nothing) if it does not finish."""
        with self._cv:
            if self._held:
                raise Busy("another hold is in force")
            self._held = True
            if not self._cv.wait_for(lambda: self._busy == 0, timeout=wait):
                self._held = False
                self._cv.notify_all()
                raise Busy("background work is still running")
        try:
            yield
        finally:
            with self._cv:
                self._held = False
                self._cv.notify_all()
