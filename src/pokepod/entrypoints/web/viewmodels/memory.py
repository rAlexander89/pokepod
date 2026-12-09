"""The Fix memory page: what people did to unblock flags, kept on this machine, with its settings."""

from __future__ import annotations

from dataclasses import dataclass, field

from pokepod.domain.board import fix_memory as rules
from pokepod.entrypoints.web.viewmodels.base import ViewModel


@dataclass
class MemoryViewModel(ViewModel):
    template = "memory.html"
    active = "settings"
    message: str = ""
    status: dict = field(default_factory=dict)
    config: dict = field(default_factory=dict)
    rows: list = field(default_factory=list)
    search: str = ""
    verdict: str = ""
    shown: dict | None = None  # the record open on the page
    verdicts: tuple = rules.VERDICTS

    @classmethod
    def load(cls, container, search: str = "", verdict: str = "", open_id: int = 0, message: str = "") -> "MemoryViewModel":
        m = container.config().memory
        with container.session() as s:
            memory = s.fix_memory()
            memory.rescore()
            status = memory.status()
            rows = memory.listing(search.strip()[:300], verdict if verdict in rules.VERDICTS else "")
            shown = memory.record(open_id) if open_id else None
        return cls(message=message, status=status, rows=rows[:200], search=search, verdict=verdict, shown=shown,
                   config={"enabled": m.enabled, "embedder": m.embedder, "remote_endpoint": m.remote_endpoint,
                           "rescore_runs": m.rescore_runs, "stale_days": m.stale_days, "max_records": m.max_records,
                           "redact": "\n".join(m.redact)})


class MemoryCommands:
    @staticmethod
    def edit(container, record_id: int, summary: str) -> str:
        with container.session() as s:
            return "Saved." if s.fix_memory().edit_summary(record_id, summary) else "Not saved: say what the flag was."

    @staticmethod
    def do_not_suggest(container, record_id: int, on: bool) -> str:
        with container.session() as s:
            s.fix_memory().do_not_suggest(record_id, on)
        return "Agents and flag cards will not suggest this fix." if on else "This fix can be suggested again."

    @staticmethod
    def delete(container, record_id: int) -> str:
        with container.session() as s:
            return "Deleted, with its vector." if s.fix_memory().delete(record_id) else "That record was already gone."

    @staticmethod
    def delete_all(container) -> str:
        with container.session() as s:
            n = s.fix_memory().delete_all()
        container.forget_setting_changes()
        return f"Deleted {n} record(s), their vectors, and the log of settings changes."

    @staticmethod
    def reindex(container) -> str:
        with container.session() as s:
            n = s.fix_memory().reindex()
        return f"Re-indexed {n} record(s)."

    @staticmethod
    def export(container) -> str:
        with container.session() as s:
            return s.fix_memory().export()
