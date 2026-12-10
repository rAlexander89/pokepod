"""Claude Code access, as a service (issue 130): where it stands, turning it on by default for a new install that can run
it, and the Enable button for one that is allowed but off.

Nothing here runs a process. What the machine has (the `claude` CLI, its login) comes from a probe the caller passes in, so
tests use fakes. Turning access on goes through the config's own methods, the ones Settings and `pokepod model set` use.
"""

from __future__ import annotations

from typing import Callable

from pokepod.domain.workspace import claude_access as access
from pokepod.domain.workspace import setup_steps
from pokepod.domain.workspace.config import Config


class NotAllowed(RuntimeError):
    """Enabling was asked for where it cannot work: the message says why, in the page's words."""


class ClaudeAccess:
    def __init__(self, *, load: Callable[[], Config], save: Callable[[Config], None],
                 probe: Callable[[], tuple[bool, bool]], environ: Callable[[], dict]):
        self._load, self._save, self._probe, self._environ = load, save, probe, environ

    def disallowed(self, cfg: Config) -> bool:
        return cfg.model.claude_code_disallowed or access.disallowed_by_env(self._environ())

    def state(self, cfg: Config | None = None) -> str:
        cfg = cfg or self._load()
        if cfg.model.claude_code_access and not self.disallowed(cfg):
            return access.ENABLED  # nothing to ask the machine
        installed, signed_in = self._probe()
        return access.assess(on=cfg.model.claude_code_access, disallowed=self.disallowed(cfg), installed=installed, signed_in=signed_in)

    def apply_default(self) -> bool:
        """A new install with nothing chosen turns Claude Code on when the machine can run it. Returns whether it did.
        An install in use, a person's choice and a disallowed machine are all left as they are."""
        cfg = self._load()
        if cfg.model.claude_code_access or cfg.model.claude_code_chosen or not setup_steps.is_new(cfg):
            return False
        if not access.default_applies(self.state(cfg), chosen=cfg.model.claude_code_chosen, new_install=True):
            return False
        cfg.enable_claude_code_by_default()
        self._save(cfg)
        return True

    def enable(self) -> str:
        """The Enable button: allowed, installed, signed in and off becomes on, as a person's choice. Anything else says why not."""
        cfg = self._load()
        state = self.state(cfg)
        if state == access.ENABLED:
            return state
        if not access.can_enable(state):
            raise NotAllowed(access.words(state).headline + ". " + access.words(state).fix)
        cfg.set_claude_code_access(True)
        self._save(cfg)
        return access.ENABLED

    def set(self, on: bool) -> None:
        """A person's choice, from Settings or `pokepod model set`. Turning it off is always theirs to do; turning it on is
        refused where the operator disallowed it. It does not check that Claude Code is installed: a person may turn it on
        before installing it, and the machine checks say what is missing."""
        cfg = self._load()
        if on and self.disallowed(cfg):
            w = access.words(access.DISALLOWED)
            raise NotAllowed(w.headline + ". " + w.fix)
        cfg.set_claude_code_access(on)
        self._save(cfg)

    def offer_to_existing(self) -> bool:
        """An install in use, with access off while Claude Code is installed and signed in, and nobody chose that: say so
        once and offer the button. Never turns anything on."""
        cfg = self._load()
        if cfg.model.claude_code_access or cfg.model.claude_code_chosen or setup_steps.is_new(cfg):
            return False
        return self.state(cfg) == access.OFF

    def view(self) -> dict:
        """What a page shows about it, from one read."""
        cfg = self._load()
        state = self.state(cfg)
        w = access.words(state)
        return {"state": state, "headline": w.headline, "detail": w.detail, "fix": w.fix, "command": w.command, "on": state == access.ENABLED,
                "can_enable": access.can_enable(state), "request": access.request_text() if state == access.DISALLOWED else "",
                "auto": cfg.model.claude_code_auto and state == access.ENABLED,
                "provider": cfg.model.provider, "model": cfg.model.model, "agent_model": cfg.agents.model}
