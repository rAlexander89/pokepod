"""An agent runner as the domain's AgentRunner, over a plugin's AgentRunner. Translates between the plugin API's
records and the domain's, the way the other contract adapters do.

The plugin contract carries less than a domain run needed. Two things do not cross it:
- the gateway's scope (`gateway_env`: role, key, database, worktree, test and app commands, bot account). A run
  cannot start the gateway without it, so a run with a scope is refused, not started with a gateway that has none;
- the access flag. The core checks it here, before the plugin is called.
The role travels as the request's `agent`; the item is not known at this layer, so it is not sent.
"""

from __future__ import annotations

from pathlib import Path

from wf import plugin_api as api
from wf.domain.execution.agent_run import AgentRunRequest, RunResult
from wf.domain.execution.model import ProviderNotAllowed


class PluginAgentRunner:
    def __init__(self, runner: api.AgentRunner, *, not_enabled: str):
        self._runner = runner
        self._not_enabled = not_enabled

    def run(self, request: AgentRunRequest) -> RunResult:
        if not request.access:
            raise ProviderNotAllowed(self._not_enabled)
        if request.gateway_env:
            raise ProviderNotAllowed(
                "agent runs cannot pass the gateway's scope yet: the plugin contract has no field for it. "
                "The run is refused rather than started with a gateway that has no role or key.")
        plugin_request = api.AgentRunRequest(
            agent=request.role, prompt=request.prompt, system_prompt=request.system_prompt, model=request.model,
            workdir=str(request.worktree), run_dir=str(request.run_dir), timeout_seconds=request.timeout)
        try:
            result = self._runner.run(plugin_request)
        except api.ContractError as e:
            raise ProviderNotAllowed(e.message) from e
        return RunResult(
            exit_code=result.exit_code, timed_out=result.status == "timed_out",
            output_path=Path(result.output_path or ""),
            final={"type": "result", "result": result.output} if result.output else None)


class NoAgentRunner:
    """The agent runner when no plugin provides one. A run says why, and none starts."""

    def __init__(self, reason: str):
        self._reason = reason

    def run(self, request: AgentRunRequest) -> RunResult:
        raise ProviderNotAllowed(self._reason)
