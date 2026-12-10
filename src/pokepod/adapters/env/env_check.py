"""What of the person's environment reaches the gateway the way an agent run starts it.

An agent run starts the gateway from Claude Code's MCP config. A server started that way is given a small environment of
its own (HOME, PATH, SHELL, TERM, USER, LOGNAME) plus what the config's `env` adds. The check starts the real gateway
program with exactly that, then asks it which allowlisted names it has. Names only; a value is never printed. It starts no
model and no Claude Code, so it shows what Pokepod passes on, not what Claude Code does on top.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess

from pokepod.domain.execution import run_env


def _fingerprints(environ: dict) -> dict[str, str]:
    return {k: hashlib.sha256(v.encode()).hexdigest()[:8] for k, v in run_env.pick(environ).items()}


def check(command: list[str], *, parent: dict | None = None, host: dict | None = None, run=subprocess.run,
          timeout: float = 30.0) -> list[dict]:
    """[{name, state}] for each name the person's environment has on the list: arrived, changed or dropped. When the gateway
    cannot be started, one row says so."""
    parent = dict(os.environ if parent is None else parent)
    sent = {**run_env.mcp_default(parent), **(run_env.pick(parent) if host is None else host)}
    try:
        out = run([*command, "--env-names"], env=sent, capture_output=True, text=True, timeout=timeout)
        got = json.loads(out.stdout.strip().splitlines()[-1]) if out.stdout.strip() else None
    except (OSError, ValueError, subprocess.SubprocessError, IndexError):
        got = None
    if not isinstance(got, dict):
        return [{"name": "gateway", "state": "dropped"}]
    return run_env.report(_fingerprints(parent), got)
