"""The Health page: what `pokepod doctor` checks, and the resolution of each thing that fails."""

from __future__ import annotations

from dataclasses import dataclass, field

from pokepod.entrypoints.web.viewmodels import resolution
from pokepod.entrypoints.web.viewmodels.base import ViewModel


@dataclass
class HealthViewModel(ViewModel):
    template = "health.html"
    active = "settings"
    lines: list = field(default_factory=list)
    failures: list = field(default_factory=list)

    @classmethod
    def load(cls, container, note: dict | None = None) -> "HealthViewModel":
        report = container.doctor_report()
        rows = [{"status": "FAILED" if ch.failed else "ok", "text": f"{ch.name}: {getattr(ch, 'detail', '')}"} for ch in report["checks"]]
        for line in report["lines"]:
            if line.startswith("       "):
                continue  # the line under a failure says what to run: the fix below says it better
            status, _, text = line.partition(" ")
            rows.append({"status": status.strip() or "ok", "text": text.strip().split(": ", 1)[-1] if status == "ok" else text.strip()})
        return cls(lines=rows, failures=resolution.cards(container, report["failures"], "/settings/health", note))
