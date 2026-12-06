"""A forge as a SourceControl. A change is a pull or merge request; its url is how the forge finds it."""

from __future__ import annotations

from pokepod import plugin_api as api
from pokepod.application.ports.forge import Forge


class ForgeSourceControl:
    def __init__(self, forge: Forge):
        self._forge = forge

    def open_change(self, repo: str, head: str, base: str, title: str, body: str) -> api.Change:
        try:
            url = self._forge.open_pr(repo, head, title, body, base=base)
        except RuntimeError as e:
            raise api.ContractError(str(e), retryable=False) from e
        return api.Change(repo=repo, ref=url, url=url)

    def change_status(self, change: api.Change) -> api.ChangeStatus:
        status = self._forge.pr_status(change.url or change.ref)
        if not status.get("ok"):
            raise api.ContractError(status.get("error") or "status unavailable", retryable=True)
        state = "merged" if status.get("merged") else (status.get("state") or "unknown").lower()
        checks = {"passed": True, "failed": False}.get(status.get("checks", ""))
        return api.ChangeStatus(state=state, approved=None, checks_passed=checks)

    def merge(self, change: api.Change) -> bool:
        return self._forge.merge_pr(change.url or change.ref)

    def runs(self, repo: str, ref: str) -> list[api.RunRecord]:
        return [api.RunRecord(id=r["id"], name=r["name"], status=r["status"],
                              conclusion=r["conclusion"] or None, url=r["url"] or None)
                for r in self._forge.runs(repo, ref)]
