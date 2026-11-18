"""The two hook points. Handlers run in priority order, lowest first; ties break by bundle name."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol, runtime_checkable

from .records import ItemRef, ModelRequest, ModelResponse


@dataclass(frozen=True)
class TransitionProposal:
    item: ItemRef
    from_state: str
    to_state: str
    actor: str


@dataclass(frozen=True)
class GuardDecision:
    allowed: bool
    reason: str = ""


@runtime_checkable
class TransitionGuard(Protocol):
    """May refuse a state change. A guard that raises refuses the change (fails closed)."""
    priority: int

    def check(self, proposal: TransitionProposal) -> GuardDecision: ...


@runtime_checkable
class ModelInterceptor(Protocol):
    """Wraps a model call. Must call `proceed` exactly once and return its response (or a replacement)."""
    priority: int

    def around(self, request: ModelRequest, proceed: Callable[[ModelRequest], ModelResponse]) -> ModelResponse: ...
