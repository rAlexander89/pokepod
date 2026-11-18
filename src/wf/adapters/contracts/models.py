"""A language model as a ModelRunner. Translates between the plugin API's records and the domain's."""

from __future__ import annotations

from wf import plugin_api as api
from wf.application.ports.model import ModelPort
from wf.domain.execution.model import Message as DomainMessage
from wf.domain.execution.model import ModelError
from wf.domain.execution.model import ModelRequest as DomainRequest

DEFAULT_MAX_TOKENS = 1024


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
            input_tokens=response.input_tokens, output_tokens=response.output_tokens))
