"""What keeps a Claude Code process Pokepod starts to what Pokepod gave it, and not to the person's own set-up.

Without this, a headless run loads the person's and the repo's settings files: their allow rules widen a role, their hooks
run, their plugins, skills and CLAUDE.md files enter the prompt. Standard library only, shared by the Claude Code plugin and
the core's Jira session.

What it cannot shut out: managed (organisation) settings, which Claude Code always applies.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

# Denied in every run. A deny rule beats any allow rule. This is a second line: the first is that no allow rule but Pokepod's
# own is loaded, so a command nobody allowed is refused anyway.
DENY = [
    "Bash(git push:*)", "Bash(git send-pack:*)", "Bash(git remote:*)", "Bash(git config:*)", "Bash(gh:*)",
    "Bash(curl:*)", "Bash(wget:*)", "Bash(ssh:*)", "Bash(scp:*)", "Bash(rsync:*)", "Bash(sudo:*)",
]

# No CLAUDE.md and no auto memory is picked up by the CLI itself: the repo's own file is handed over by `repo_memory`.
QUIET_ENV = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}

# For a run with a shell of its own: nothing that logs in to a remote, and git may use no transport at all.
NO_REMOTE_DROP = ("SSH_AUTH_SOCK", "SSH_ASKPASS", "GIT_ASKPASS", "GH_TOKEN", "GITHUB_TOKEN")
NO_REMOTE_SET = {"GIT_ALLOW_PROTOCOL": "none", "GIT_TERMINAL_PROMPT": "0"}

# The only things taken from the person's settings file: where the model is reached. Without these, someone whose provider or
# proxy is set there could not run at all once the file is no longer loaded. Handed over as environment, never on the command line.
PROVIDER_ENV = (
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "AWS_REGION", "AWS_PROFILE",
    "ANTHROPIC_BASE_URL", "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_PROJECT_ID", "CLOUD_ML_REGION",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS",
)

MEMORY_FILES = ("CLAUDE.md", ".claude/CLAUDE.md")
MEMORY_LIMIT = 40_000


def provider_env(environ: dict[str, str]) -> dict[str, str]:
    """The provider and proxy variables from the person's settings file that the environment does not already hold."""
    folder = Path(environ.get("CLAUDE_CONFIG_DIR") or Path(environ.get("HOME") or Path.home()) / ".claude")
    try:
        found = json.loads((folder / "settings.json").read_text()).get("env") or {}
        return {k: str(found[k]) for k in PROVIDER_ENV if k in found and k not in environ}
    except (OSError, ValueError, AttributeError):
        return {}


def locked_env(environ: dict[str, str], *, no_remote: bool = False) -> dict[str, str]:
    """The environment for a run: `environ`, kept quiet, and for a run with its own shell, with no way to a remote."""
    env = {**environ, **provider_env(environ), **QUIET_ENV}
    if no_remote:
        for name in NO_REMOTE_DROP:
            env.pop(name, None)
        env.update(NO_REMOTE_SET)
    return env


def repo_memory(worktree: str | os.PathLike) -> str:
    """The repo's own CLAUDE.md, as text to add to the system prompt. A link that leads out of the repo is not followed, and
    `@` imports are not expanded."""
    root = Path(worktree).resolve()
    parts = []
    for name in MEMORY_FILES:
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            continue
        try:
            text = path.read_text(errors="replace").strip()
        except OSError:
            continue
        if text:
            parts.append(f"The repository's {name}:\n\n{text}")
    return "\n\n".join(parts)[:MEMORY_LIMIT]


def connector_lock(flags: frozenset[str] | set[str] = frozenset()) -> list[str]:
    """For a run that needs the person's own connectors. A connector can be set up in the person's user settings, so
    `--restricted` and `--setting-sources ""` both lose it (checked against the real CLI: the Atlassian tools vanished). So the
    user settings are loaded and nothing from the repo or the folder, with every hook off. What the run may do is still held by
    the caller: built-in tools off or listed, and a deny list that beats any allow rule. `flags` is kept for callers."""
    return ["--setting-sources", "user", "--settings", json.dumps({"disableAllHooks": True})]
