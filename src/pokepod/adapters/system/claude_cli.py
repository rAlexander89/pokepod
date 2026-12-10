"""The claude CLI's name and the environment its processes run in. The Claude Code plugin has its own copy; the core
keeps this one for the checks and the Jira session, which run the CLI too."""

from __future__ import annotations

import os
import re
import subprocess
from functools import lru_cache

CLAUDE_BIN = "claude"

# If either of these is set, Claude Code bills that key instead of the subscription login.
# Runs must not inherit them, or a subscription run quietly becomes API spend.
KEY_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


def subscription_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    """A copy of the environment with the API key variables removed."""
    env = dict(os.environ if environ is None else environ)
    for name in KEY_VARS:
        env.pop(name, None)
    return env


@lru_cache(maxsize=8)
def cli_flags(claude_bin: str) -> frozenset[str]:
    """The flags this CLI says it has, read from `--help`. Empty when it cannot be asked."""
    try:
        out = subprocess.run([claude_bin, "--help"], capture_output=True, text=True, timeout=20, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    return frozenset(re.findall(r"--[a-z][a-z-]+", out or ""))
