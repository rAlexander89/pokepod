"""An agent runner as the domain's AgentRunner, over a plugin's AgentRunner. Translates between the plugin API's
records and the domain's, the way the other contract adapters do.

The gateway's scope (`gateway_env`: role, key, database, worktree, test and app commands, bot account) travels as
the request's `env`: the runner hands it to the tool server without reading it. The access flag does not cross; the
core checks it here, before the plugin is called. The role travels as the request's `agent`; the item is not known at
this layer, so it is not sent.
"""

from __future__ import annotations

from pathlib import Path

from pokepod import plugin_api as api
from pokepod.domain.execution.agent_run import AgentRunRequest, RunResult
from pokepod.domain.execution.model import ProviderNotAllowed
from pokepod.domain.execution.usage import TokenUsage


class PluginAgentRunner:
    def __init__(self, runner: api.AgentRunner, *, not_enabled: str, host_env=None):
        self._runner = runner
        self._not_enabled = not_enabled
        self._host_env = host_env  # () -> the names of the person's environment the gateway needs (domain.execution.run_env)

    def run(self, request: AgentRunRequest) -> RunResult:
        if not request.access:
            raise ProviderNotAllowed(self._not_enabled)
        plugin_request = api.AgentRunRequest(
            agent=request.role, prompt=request.prompt, system_prompt=request.system_prompt, model=request.model,
            tools=tuple(request.tools), skills=tuple(request.skills), workdir=str(request.worktree), run_dir=str(request.run_dir), timeout_seconds=request.timeout, max_cost_usd=request.max_cost_usd,
            env={**(self._host_env() if self._host_env else {}), **request.gateway_env})  # the run's own scope wins
        try:
            result = self._runner.run(plugin_request)
        except api.ContractError as e:
            raise ProviderNotAllowed(e.message) from e
        u = result.usage
        return RunResult(
            exit_code=result.exit_code, timed_out=result.status == "timed_out",
            output_path=Path(result.output_path or ""),
            final={"type": "result", "result": result.output} if result.output else None,
            usage=None if u is None else TokenUsage(u.model, u.input_tokens, u.output_tokens, u.cache_read_tokens,
                                                    u.cache_write_tokens))


class NoAgentRunner:
    """The agent runner when no plugin provides one. A run says why, and none starts."""

    def __init__(self, reason: str):
        self._reason = reason

    def run(self, request: AgentRunRequest) -> RunResult:
        raise ProviderNotAllowed(self._reason)
