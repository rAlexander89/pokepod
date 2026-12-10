"""Settings > Updates: the version you run, whether a newer one is out, the steps to get it, and a button for each that shows
its command first. It makes no request when it opens; "Check now" does."""

from __future__ import annotations

from dataclasses import dataclass, field

from pokepod.domain.workspace import release as rel
from pokepod.domain.workspace import update_plan as plans
from pokepod.entrypoints.web.viewmodels.base import ViewModel


def _when(container, at) -> str:
    if not at:
        return "never"
    ago = max(0, int(container.clock() - at))
    if ago < 90:
        return "just now"
    if ago < 5400:
        return f"{ago // 60} minutes ago"
    if ago < 129600:
        return f"{ago // 3600} hours ago"
    return f"{ago // 86400} days ago"


@dataclass
class UpdatesViewModel(ViewModel):
    template = "updates.html"
    active = "settings"
    message: str = ""
    installed: str = ""
    stale_source: str = ""  # the version the checkout says, when the install has not caught up with it
    kind: str = ""
    daily: bool = True
    last: str = "never"
    last_error: str = ""
    latest_tag: str = ""
    latest_url: str = ""
    verdict: str = ""  # newer, same, older, none, unknown, or "" when nothing has been looked at in this session
    changes: list = field(default_factory=list)
    steps: list = field(default_factory=list)  # [{"label", "command"}], when the plan is shown
    refusals: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    target: str = ""
    running: dict = field(default_factory=dict)
    word: str = plans.CONFIRM_WORD

    @classmethod
    def load(cls, container, *, plan: bool = False, message: str = "") -> "UpdatesViewModel":
        svc = container.updates()
        facts = container.version_facts()
        info = svc._install.detect()
        stored = svc.last() or {}
        found = container.update_found()
        poller = container.scheduler().pollers.get("updates")
        vm = cls(message=message, installed=facts["installed"], stale_source=facts["source"] if facts["stale"] else "",
                 kind=plans.KIND_WORDS.get(info.kind, info.kind) + (f" at {info.root}" if info.root else "") + (f" ({info.why})" if info.why else ""),
                 daily=bool(poller and poller.enabled()), last=_when(container, stored.get("checked_at")),
                 last_error=stored.get("error", ""), latest_tag=stored.get("latest_tag", ""), running=container.update_run_state())
        if found is not None and not found.error:
            vm.verdict = found.verdict
            if found.latest:
                vm.latest_tag, vm.latest_url = found.latest.tag, found.latest.url
                vm.changes = [line for line in rel.summary([rel.Section(found.latest.version, found.latest.tag, "", found.latest.notes)], limit=12).splitlines() if line]
        elif found is not None:
            vm.last_error = found.error
        else:
            mine, tag = rel.parse(facts["installed"]), rel.parse(vm.latest_tag)
            if tag is not None and mine is not None:
                vm.verdict = rel.compare(mine, tag)
        if plan and vm.latest_tag:
            prepared = svc.prepare(to=vm.latest_tag, online=False)
            vm.target = prepared.plan.target
            vm.steps = [{"label": s.label, "command": s.command} for s in prepared.plan.steps]
            vm.refusals, vm.notes = list(prepared.plan.refusals), list(prepared.plan.notes)
            if prepared.said:
                vm.notes.append(prepared.said)
        return vm
