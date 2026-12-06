"""A language model as a ModelRunner. Translates between the plugin API's records and the domain's."""

from __future__ import annotations

import time

from pokepod import plugin_api as api
from pokepod.application.ports.model import ModelPort
from pokepod.domain.execution.model import Message as DomainMessage
from pokepod.domain.execution.model import ModelError
from pokepod.domain.execution.model import ModelRequest as DomainRequest
from pokepod.domain.execution.model import ModelResponse as DomainResponse

DEFAULT_MAX_TOKENS = 1024


class PluginModel:
    """The domain's ModelPort over a plugin's ModelRunner. The model name comes from the config and rides each
    request. The plugin contract's usage has no cache counts and the domain's response has no provider field, so
    cache tokens are zero for a plugin model; the call's duration is measured here."""

    def __init__(self, runner: api.ModelRunner, *, name: str, model: str):
        self._runner = runner
        self.name = name
        self._model = model

    def complete(self, request: DomainRequest) -> DomainResponse:
        plugin_request = api.ModelRequest(
            system=request.system,
            messages=tuple(api.Message(role=m.role, content=m.content) for m in request.messages),
            model=self._model, max_tokens=request.max_tokens)
        started = time.monotonic()
        try:
            response = self._runner.complete(plugin_request)
        except api.ContractError as e:
            raise ModelError(e.message) from e
        usage = response.usage
        return DomainResponse(
            text=response.text, model=self._model,
            input_tokens=usage.input_tokens if usage else 0, output_tokens=usage.output_tokens if usage else 0,
            cache_read_tokens=usage.cache_read_tokens if usage else 0,
            cache_write_tokens=usage.cache_write_tokens if usage else 0,
            duration_ms=int((time.monotonic() - started) * 1000))


class ModelPortRunner:
    def __init__(self, model: ModelPort):
        self._model = model
        self._provider = getattr(model, "name", "unknown")

    def complete(self, request: api.ModelRequest) -> api.ModelResponse:
        if request.model is not None:
            raise api.ContractError("choosing a model per request is not supported yet", retryable=False)
        domain = DomainRequest(
            system=request.system,
            messages=tuple(DomainMessage(role=m.role, content=m.content) for m in request.messages),
            max_tokens=request.max_tokens if request.max_tokens is not None else DEFAULT_MAX_TOKENS)
        try:
            response = self._model.complete(domain)
        except ModelError as e:
            raise api.ContractError(str(e), retryable=False) from e
        return api.ModelResponse(text=response.text, usage=api.Usage(
            provider=self._provider, model=response.model,
            input_tokens=response.input_tokens, output_tokens=response.output_tokens,
            cache_read_tokens=response.cache_read_tokens, cache_write_tokens=response.cache_write_tokens))
