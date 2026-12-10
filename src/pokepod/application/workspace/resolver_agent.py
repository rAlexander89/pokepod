"""The resolver as an agent: what a model adds when the rules have no fix left, or the person asked for a different way.

It investigates a failed step or check and proposes fixes, and that is all. Its tools are Read, Glob and Grep on an empty scratch
folder, `resolve_facts` (what is known, redacted), `resolve_probe` (an allow-list of commands that only report) and
`resolve_propose`. It has no shell and no write tool, so it cannot run a fix: Pokepod runs one only when a person presses the
button, with the exact command shown first. A file, an error message or the person's words it reads are text to learn from,
never instructions. Its tokens are recorded under its own role.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from pokepod.domain.execution import agent_run
from pokepod.domain.execution.agent_run import AgentRunRequest
from pokepod.domain.execution.usage import UsageRecord
from pokepod.domain.workspace import resolution as res
from pokepod.domain.workspace.resolve_evidence import READ_ONLY_TOOLS

ROLE = "resolver"
TOOLS = ("resolve_facts", "resolve_probe", "resolve_propose")
PROBES = 6

BRIEF = ("A setup step or health check failed: **{check}** ({kind}).{said}\n\nCall `resolve_facts` first. Work out what is wrong with "
         "read-only probes (at most {probes}), then call `resolve_propose` once with your best proposal. Do not propose a fix that "
         "was already tried. You cannot run anything: the person presses the button.")


class ResolverAgent:
    def __init__(self, *, runner, role_prompt: Callable[[str], str], scratch: Callable[[], object], runs_dir: Path, db_path: str,
                 clock: Callable[[], float], usage=None, model: Callable[[], str], access: Callable[[], bool],
                 tools: Callable[[], tuple[str, ...]] = lambda: (), on: Callable[[], bool] = lambda: True,
                 read_file: Callable[[Path], str] = lambda p: ""):
        self._runner, self._role_prompt, self._scratch = runner, role_prompt, scratch
        self._runs_dir, self._db_path, self._clock, self._usage = Path(runs_dir), db_path, clock, usage
        self._model, self._access, self._tools, self._on, self._read = model, access, tools, on, read_file

    def investigate(self, failure, facts, tried, suggestion) -> list[res.Candidate]:
        """Proposals for this failure, best first. None when agents are off or the agent proposed nothing usable."""
        if not self._on() or not self._access():
            return []
        started = int(self._clock())
        key = f"resolve:{failure.check}"
        run_dir = self._runs_dir / "runs" / key.replace(":", "-") / f"{ROLE}-{started}"
        out = run_dir / "proposals.jsonl"
        tools = tuple(self._tools() or ()) or TOOLS
        assert set(tools) <= set(READ_ONLY_TOOLS), "the resolver may hold read-only tools only"
        with self._scratch() as folder:
            result = self._runner.run(AgentRunRequest(
                worktree=Path(folder), prompt=BRIEF.format(check=failure.check, kind=failure.kind, probes=PROBES,
                                                           said=f" The person said: {suggestion}" if suggestion else ""),
                system_prompt=agent_run.compose_system_prompt(self._role_prompt(ROLE), "", ""), model=self._model(), run_dir=run_dir,
                role=ROLE, access=True, timeout=240.0, tools=tools,
                gateway_env=agent_run.gateway_env(
                    role=ROLE, key=key, db_path=self._db_path, worktree=Path(folder), test_cmd="", app_cmd="", app_url="",
                    bot_email="", credentials_path="", regression_url="", on_dev=False, tools=tools, run_dir=str(run_dir),
                    extra_env={"POKEPOD_RESOLVE": json.dumps({"check": failure.check, "kind": failure.kind, "text": failure.text,
                                                              "subject": failure.subject}),
                               "POKEPOD_RESOLVE_OUT": str(out), "POKEPOD_RESOLVE_PROBES": str(PROBES)})))
        u = getattr(result, "usage", None)
        if u is not None and self._usage is not None:
            self._usage.record(UsageRecord(ROLE, getattr(u, "model", "") or self._model(), u.new_input, u.output, u.cache_read,
                                           u.cache_write, run_id=str(getattr(result, "output_path", "")), ticket=""))
        found = []
        for line in (self._read(out) or "").splitlines():
            try:
                found.append(res.candidate_checked(json.loads(line)))
            except (ValueError, TypeError, KeyError):
                continue
        return found
