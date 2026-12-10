"""What resolving a failure needs from outside: read-only probes, a way to run an approved fix, somewhere to keep the history
of what was tried, and (optionally) an investigator that can read more than the rules can."""

from __future__ import annotations

from typing import Protocol

from pokepod.domain.workspace.resolution import Candidate, Failure, Tried


class Probe(Protocol):
    """Runs one read-only command from the allow-list and says what it printed. Anything else is refused."""
    def __call__(self, argv: tuple[str, ...]) -> dict: ...  # {"code": int, "out": str}


class FixRunner(Protocol):
    """Runs a fix the person approved. `run` waits and returns the output; `start` leaves it running (a browser sign-in)."""
    def run(self, argv: tuple[str, ...], timeout: float = 180.0) -> dict: ...  # {"code": int, "out": str}
    def start(self, argv: tuple[str, ...]) -> dict: ...  # {"code": 0 when it started, "out": why not}


class ResolutionStore(Protocol):
    def get(self, rid: str) -> dict | None: ...
    def put(self, row: dict) -> None: ...
    def rows(self) -> list[dict]: ...


class Investigator(Protocol):
    """Reads what the rules cannot and proposes candidates. It has read-only tools only, and it never runs a fix."""
    def investigate(self, failure: Failure, facts: dict, tried: list[Tried], suggestion: str) -> list[Candidate]: ...
