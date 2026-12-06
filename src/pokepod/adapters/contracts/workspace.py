"""A git worktree per item, as a Workspace. The engine keeps worktrees between runs; there is no release step
yet, so the contract's `release` is not provided here."""

from __future__ import annotations

from pathlib import Path

from pokepod import plugin_api as api
from pokepod.application.ports.delivery import Workspace as GitWorkspacePort


class GitWorkspaceAdapter:
    def __init__(self, workspace: GitWorkspacePort):
        self._ws = workspace

    def prepare(self, ref: api.ItemRef) -> Path:
        return self._ws.ensure_worktree(ref.key)

    def head(self, ref: api.ItemRef) -> str:
        return self._ws.worktree_head(ref.key)

    def diff(self, ref: api.ItemRef) -> str:
        return self._ws.diff_text(ref.key)

    def push(self, ref: api.ItemRef) -> api.PushResult:
        ok, message = self._ws.push_branch(ref.key)
        return api.PushResult(ok=ok, message=message)
