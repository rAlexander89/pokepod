"""An app Pokepod started that outlived the process that started it, and whether it is safe to stop. Pure.

An agent run starts the app from its gateway. When the gateway is killed hard (SIGKILL, a crash, power) nothing stops the
app, and it keeps its port. Each start is written down with the pid, the time the system says that process began, and the
process that started it. Later, a process is stopped only if it is still the one that was written down.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

SESSION = "session"    # started for an agent run: it should end with the run, and is an orphan when the run's gateway is gone
DETACHED = "detached"  # started by `pokepod env up`, to keep running: tracked by its own state file, never stopped here

ORPHAN, OWNED, GONE, CHANGED = "orphan", "owned", "gone", "changed"


@dataclass(frozen=True)
class Started:
    pid: int
    began: str          # when the system says this process began (`ps lstart`), so a reused pid is not mistaken for it
    command: str        # what was run, for the person to read
    owner_pid: int      # the process that started it
    owner_began: str
    kind: str = SESSION
    port: int | None = None
    key: str = ""       # the ticket it was for
    recorded_at: int = 0

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def of(cls, raw: dict) -> "Started | None":
        try:
            return cls(pid=int(raw["pid"]), began=str(raw["began"]), command=str(raw.get("command", "")),
                       owner_pid=int(raw["owner_pid"]), owner_began=str(raw.get("owner_began", "")),
                       kind=str(raw.get("kind", SESSION)), port=raw.get("port"), key=str(raw.get("key", "")),
                       recorded_at=int(raw.get("recorded_at", 0)))
        except (KeyError, TypeError, ValueError):
            return None


def judge(record: Started, process: dict | None, owner_began: str | None) -> str:
    """`process` is what the system says about record.pid now: {"began": ..., "leader": bool}, or None when there is none.
    A process that began at another time, or no longer leads its own group (the app was started as a group leader), is a
    different process that was given the same number: it is left alone and the record is dropped."""
    if process is None:
        return GONE
    if process["began"] != record.began or not process["leader"]:
        return CHANGED
    if owner_began is not None and owner_began == record.owner_began and record.owner_pid != 0:
        return OWNED
    return ORPHAN if record.kind == SESSION else OWNED
