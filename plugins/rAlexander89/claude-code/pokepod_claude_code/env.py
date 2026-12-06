"""The environment a Claude Code process runs in, and the CLI's name. Standard library only."""

from __future__ import annotations

import os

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
