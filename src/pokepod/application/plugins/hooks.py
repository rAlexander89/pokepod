"""Running the hook points: the model call chain, and event delivery after commit.

Handlers are isolated: an interceptor's failure is the call's failure (it is a model call), but a subscriber's
failure is logged and does not undo or block the others.
"""

from __future__ import annotations

from typing import Callable, Sequence

from pokepod import plugin_api as api


class InterceptedRunner:
    """A ModelRunner whose calls pass through each interceptor. The first in priority order is the outermost."""

    def __init__(self, runner: api.ModelRunner, interceptors: Sequence[api.ModelInterceptor]):
        self._runner = runner
        self._interceptors = list(interceptors)

    def complete(self, request: api.ModelRequest) -> api.ModelResponse:
        def call(index: int, req: api.ModelRequest) -> api.ModelResponse:
            if index == len(self._interceptors):
                return self._runner.complete(req)
            return self._interceptors[index].around(req, lambda r: call(index + 1, r))
        return call(0, request)


class EventDelivery:
    """Hands each named event to its subscribers, after the change that caused it has committed."""

    def __init__(self, subscribers: Callable[[str], Sequence], log: Callable[[str], None] = lambda message: None):
        self._subscribers = subscribers
        self._log = log

    def publish(self, event: api.Event) -> None:
        for subscription in self._subscribers(event.name):
            try:
                subscription.handler(event)
            except Exception as e:  # recorded, and the other subscribers still run
                self._log(f"{subscription.plugin} failed on {event.name}: {e}")
