"""Reinstall: what a fresh install removes, what it keeps, and what stops it. Pure: it decides from facts it is given.

Pokepod removes only what it made. The facts name those things (the database, the config, saved browser sessions, the
folders of its runs, the checkouts it made for tickets, the record of apps it started). Everything else, a person's
repositories above all, is not in the list and so cannot be removed. Values are never in a fact: names, paths and sizes.
"""

from __future__ import annotations

from dataclasses import dataclass, field

SETTINGS, DATA, MEMORY, SESSIONS, RUNS, WORKTREES, STARTED, BACKUPS, OTHER = (
    "settings", "data", "memory", "sessions", "runs", "worktrees", "started", "backups", "other")

# group -> the words a person sees, and the flag that keeps it
LABELS = {
    SETTINGS: "Settings (the config file and its lock)",
    DATA: "The board database: tickets, evals, notices, usage",
    MEMORY: "Fix memory, app notes and outcomes (inside the database)",
    SESSIONS: "Saved browser sign-ins (cookies)",
    RUNS: "Run folders: agent output, scout and eval scratch checkouts",
    WORKTREES: "Ticket checkouts Pokepod made",
    STARTED: "The record of apps Pokepod started",
    BACKUPS: "Backups",
    OTHER: "Not made by a known Pokepod step",
}
KEEP_FLAGS = {"settings": SETTINGS, "sessions": SESSIONS, "memory": MEMORY}
CONFIRM_WORD = "reinstall"


@dataclass(frozen=True)
class Item:
    group: str
    path: str
    size: int
    label: str = ""


@dataclass(frozen=True)
class Tree:
    """A checkout Pokepod made for a ticket, and what is wrong with removing it ("" when nothing)."""
    path: str
    problem: str = ""


@dataclass(frozen=True)
class Found:
    items: tuple[Item, ...] = ()
    trees: tuple[Tree, ...] = ()
    running: tuple[str, ...] = ()  # what is still running: an app, a run, a server, each in a short sentence
    protected: tuple[str, ...] = ()  # paths that are the person's own (repositories, home): never removed, never inside a removal


@dataclass(frozen=True)
class Plan:
    remove: tuple[Item, ...]
    keep: tuple[Item, ...]
    blocked: tuple[str, ...]
    keep_memory: bool = False
    trees: tuple[Tree, ...] = ()
    notes: tuple[str, ...] = field(default=())

    @property
    def ok(self) -> bool:
        return not self.blocked

    def total(self) -> int:
        return sum(i.size for i in self.remove)


def build(found: Found, *, keep: frozenset[str] = frozenset(), worktrees: bool = False, force: bool = False,
          running_ok: bool = False) -> Plan:
    """The plan for these facts and choices. `keep` holds names from KEEP_FLAGS. Worktrees go only with `worktrees`, and
    a checkout with unsaved work blocks the plan unless `force`. Anything that is not Pokepod's is kept."""
    kept_groups = {KEEP_FLAGS[k] for k in keep if k in KEEP_FLAGS}
    remove, kept, blocked, notes = [], [], [], []
    for item in found.items:
        if item.group in (BACKUPS, OTHER) or item.group in kept_groups:
            kept.append(item)
        elif item.group == WORKTREES and not worktrees:
            kept.append(item)
        elif _inside_protected(item.path, found.protected):
            kept.append(item)
            notes.append(f"{item.path} is, or holds, one of your own folders, so it was left alone")
        else:
            remove.append(item)
    if not running_ok:
        blocked.extend(found.running)
    if worktrees and not force:
        blocked.extend(f"{t.path}: {t.problem}. Save it, or use --force to remove it anyway" for t in found.trees if t.problem)
    return Plan(tuple(remove), tuple(kept), tuple(blocked), keep_memory=MEMORY in kept_groups,
                trees=found.trees if worktrees else (), notes=tuple(notes))


def _inside_protected(path: str, protected: tuple[str, ...]) -> bool:
    """True when the path is one of the protected folders, holds one, or sits inside one that is not a checkout of ours."""
    p = path.rstrip("/")
    for q in protected:
        q = q.rstrip("/")
        if p == q or q.startswith(p + "/"):
            return True
    return False


def size_text(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def lines(plan: Plan, *, backup: bool = True) -> list[str]:
    """The dry run, as plain lines: what goes, what stays, what stops it."""
    out: list[str] = []
    if plan.remove or plan.keep_memory:
        out.append("Would remove:")
        for group in (SETTINGS, DATA, SESSIONS, RUNS, WORKTREES, STARTED):
            rows = [i for i in plan.remove if i.group == group]
            if rows:
                out.append(f"  {LABELS[group]}  ({size_text(sum(i.size for i in rows))})")
                out.extend(f"    {i.path}" for i in rows)
        if any(i.group == DATA for i in plan.remove) and not plan.keep_memory:
            out.append(f"  {LABELS[MEMORY]}  (go with the database)")
    else:
        out.append("Nothing to remove: this looks like a fresh install already.")
    kept = [i for i in plan.keep]
    if kept or plan.keep_memory:
        out.append("Would keep:")
        for group in (SETTINGS, SESSIONS, WORKTREES, BACKUPS, OTHER):
            rows = [i for i in kept if i.group == group]
            if rows:
                out.append(f"  {LABELS[group]}  ({size_text(sum(i.size for i in rows))})")
                out.extend(f"    {i.path}" for i in rows)
        if plan.keep_memory:
            out.append(f"  {LABELS[MEMORY]}  (copied into the new database)")
    out.append("Never touched: your repositories and any file Pokepod did not make. Branches in your repositories stay.")
    out.append("Never touched: the connection that pokepod init made to Claude Code (remove it there if you want it gone).")
    out.append("A backup of the database and config is made first." if backup else "No backup will be made (--no-backup).")
    out.extend(f"Note: {n}" for n in plan.notes)
    for b in plan.blocked:
        out.append(f"BLOCKED: {b}")
    return out
