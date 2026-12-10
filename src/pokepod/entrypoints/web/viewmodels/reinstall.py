"""Settings > Reinstall: the same dry run as `pokepod reinstall`, and a confirm that does it."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from pokepod.application.maintenance import Busy
from pokepod.bootstrap import plugin_namespaces, reinstall_disk as disk, started_apps as leftovers, upgrade
from pokepod.domain.workspace import reinstall as rules
from pokepod.entrypoints.web.viewmodels.base import ViewModel

KEEPS = ("settings", "sessions", "memory")


def _world(container):
    cfg = container.config()
    runs = Path(os.path.expanduser(cfg.agents.runs_dir))
    repos = tuple(r.path for r in cfg.repos)
    found = disk.find(db=container.db_path, config=container.config_path, runs_dir=runs, started_dir=leftovers.folder(),
                      repos=repos, check_server=False)  # the server is this very process
    return runs, found


def _plan(container, keep, worktrees: bool, force: bool):
    runs, found = _world(container)
    return runs, found, rules.build(found, keep=frozenset(keep), worktrees=worktrees, force=force)


@dataclass
class ReinstallViewModel(ViewModel):
    template = "reinstall.html"
    active = "settings"
    message: str = ""
    groups: list = field(default_factory=list)  # [{"label", "size", "paths", "kept"}]
    notes: list = field(default_factory=list)
    blocked: list = field(default_factory=list)
    keep: tuple = ()
    worktrees: bool = False
    force: bool = False
    backup: bool = True
    nothing: bool = False
    word: str = rules.CONFIRM_WORD
    scratch_help: str = "POKEPOD_HOME=/tmp/wizard pokepod reinstall --scratch /tmp/wizard"

    @classmethod
    def load(cls, container, keep=(), worktrees: bool = False, force: bool = False, backup: bool = True,
             message: str = "") -> "ReinstallViewModel":
        _runs, _found, plan = _plan(container, keep, worktrees, force)
        groups = []
        for kept, rows in ((False, plan.remove), (True, plan.keep)):
            for group in (rules.SETTINGS, rules.DATA, rules.SESSIONS, rules.RUNS, rules.WORKTREES, rules.STARTED, rules.BACKUPS, rules.OTHER):
                part = [i for i in rows if i.group == group]
                if part:
                    groups.append({"label": rules.LABELS[group], "size": rules.size_text(sum(i.size for i in part)),
                                   "paths": [i.path for i in part], "kept": kept})
        if any(i.group == rules.DATA for i in plan.remove):
            groups.append({"label": rules.LABELS[rules.MEMORY], "size": "", "paths": [], "kept": plan.keep_memory,
                           "note": "copied into the new database" if plan.keep_memory else "goes with the database"})
        return cls(message=message, groups=groups, notes=list(plan.notes), blocked=list(plan.blocked), keep=tuple(keep),
                   worktrees=worktrees, force=force, backup=backup, nothing=not (plan.remove or plan.keep_memory))


HOLD_WAIT = 30.0  # seconds a reinstall waits for a running poller or cycle before it says to try again


class ReinstallCommands:
    @staticmethod
    def run(container, keep, worktrees: bool, force: bool, backup: bool, confirm: str) -> tuple[bool, str]:
        """(done, a sentence). Nothing happens unless the word was typed."""
        if confirm.strip().lower() != rules.CONFIRM_WORD:
            return False, f"Nothing was removed: type {rules.CONFIRM_WORD} to confirm."
        runs, found, plan = _plan(container, keep, worktrees, force)
        if not plan.ok:
            return False, "Nothing was removed. " + " ".join(plan.blocked)
        roots = (container.db_path.parent, container.config_path.parent, runs, leftovers.folder())
        migrate = lambda db: upgrade(db, extra=plugin_namespaces(container.plugins))  # noqa: E731
        try:
            with container.maintenance.hold(wait=HOLD_WAIT):  # the loop and the pollers stop writing while the database is rebuilt
                report = disk.execute(plan, found, db=container.db_path, config=container.config_path, roots=roots,
                                      migrate=migrate, started_dir=leftovers.folder(), make_backup=backup)
        except Busy:
            return False, "Nothing was removed: background work is still running. Try again in a minute, or run `pokepod reinstall` with the server stopped."
        except Exception as e:  # the page says what went wrong; nothing further was removed
            return False, f"Nothing further was removed: {e}"
        tail = f" Backup: {report.backup}." if report.backup else ""
        return not report.errors, f"Reinstalled.{tail}" + (" Could not remove: " + "; ".join(report.errors) if report.errors else "")
