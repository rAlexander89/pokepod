"""Remember the apps Pokepod started, and stop the ones left behind when the process that started them was killed.

The record is a small JSON file in a folder under the temp directory named for this install's database (`POKEPOD_STARTED_DIR` to move it). A process is only
ever stopped when the system still shows the same pid that began at the same time and still leads its own process group,
and the process that started it is gone. Anything else is left alone, and the record is dropped.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from pokepod.adapters.config import home
from pokepod.domain.execution import leftovers as judging
from pokepod.domain.execution.leftovers import Started

FILE = "started.json"


def folder() -> Path:
    """Where this install keeps its record: under POKEPOD_HOME, or a folder in the temp directory named for this install's
    database, so two installs on one machine never see (or reset) each other's started apps."""
    chosen = home.started_dir()
    if chosen:
        return chosen
    which = hashlib.sha256(str(home.db_path().expanduser().resolve()).encode()).hexdigest()[:10]
    return Path(tempfile.gettempdir()) / f"pokepod-started-{which}"


def look(pid: int, *, run=subprocess.run) -> dict | None:
    """What the system says about a process: when it began and whether it leads its own group. None when it is not there
    or `ps` cannot say (nothing is claimed then)."""
    try:
        out = run(["ps", "-o", "pgid=,lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if not out:
        return None
    pgid, _, began = out.partition(" ")
    if not pgid.isdigit() or not began.strip():
        return None
    return {"began": " ".join(began.split()), "leader": int(pgid) == pid}


def _read(path: Path) -> list[Started]:
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    rows = [Started.of(r) for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []
    return [r for r in rows if r is not None]


class _Locked:
    """The registry file, held while it is read and written, across processes."""

    def __init__(self, where: Path):
        where.mkdir(parents=True, exist_ok=True)
        self._path = where / FILE
        self._lock = open(where / (FILE + ".lock"), "w")

    def __enter__(self) -> "_Locked":
        fcntl.flock(self._lock, fcntl.LOCK_EX)
        return self

    def __exit__(self, *_exc) -> None:
        fcntl.flock(self._lock, fcntl.LOCK_UN)
        self._lock.close()

    def rows(self) -> list[Started]:
        return _read(self._path)

    def save(self, rows: list[Started]) -> None:
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps([r.as_dict() for r in rows], indent=1) + "\n")
        os.replace(tmp, self._path)


def record(pid: int, command: str, *, kind: str = judging.SESSION, port: int | None = None, key: str = "",
           where: Path | None = None, look=look, clock=time.time) -> bool:
    """Write down a process just started. Never raises: not being able to remember it must not fail a start."""
    try:
        mine, owner = look(pid), look(os.getpid())
        if mine is None or owner is None:
            return False
        item = Started(pid=pid, began=mine["began"], command=command[:300], owner_pid=os.getpid(), owner_began=owner["began"],
                       kind=kind, port=port, key=key, recorded_at=int(clock()))
        with _Locked(where or folder()) as reg:
            reg.save([r for r in reg.rows() if r.pid != pid] + [item])
        return True
    except Exception:
        return False


def forget(pid: int, *, where: Path | None = None) -> None:
    try:
        with _Locked(where or folder()) as reg:
            reg.save([r for r in reg.rows() if r.pid != pid])
    except Exception:
        pass


def survey(*, where: Path | None = None, look=look, prune: bool = False) -> list[tuple[Started, str]]:
    """Every record with the verdict on it. With `prune` the records of processes that are gone, or were reused by another
    program, are dropped from the file."""
    with _Locked(where or folder()) as reg:
        rows = reg.rows()
        out = [(r, judging.judge(r, look(r.pid), (look(r.owner_pid) or {}).get("began"))) for r in rows]
        if prune:
            reg.save([r for r, v in out if v in (judging.ORPHAN, judging.OWNED)])
    return out


def orphans(*, where: Path | None = None, look=look) -> list[Started]:
    return [r for r, v in survey(where=where, look=look, prune=True) if v == judging.ORPHAN]


def stop(rows: list[Started], *, where: Path | None = None, look=look, kill=os.killpg, sleep=time.sleep,
         grace: float = 5.0) -> list[Started]:
    """Stop these, each only after looking again: the same pid, the same start time, still a group leader, owner gone."""
    done = []
    for r in rows:
        verdict = judging.judge(r, look(r.pid), (look(r.owner_pid) or {}).get("began"))
        if verdict != judging.ORPHAN:
            continue
        try:
            kill(r.pid, signal.SIGTERM)
        except OSError:
            pass
        waited = 0.0
        while look(r.pid) is not None and waited < grace:
            sleep(0.25)
            waited += 0.25
        again = look(r.pid)
        if again is not None and again["began"] == r.began:
            try:
                kill(r.pid, signal.SIGKILL)
            except OSError:
                pass
        done.append(r)
    with _Locked(where or folder()) as reg:
        gone = {r.pid for r in done}
        reg.save([r for r in reg.rows() if r.pid not in gone])
    return done


def reap(*, where: Path | None = None, look=look, kill=os.killpg, sleep=time.sleep) -> list[Started]:
    """Called before an app is started: stop what an earlier, killed run left. Never raises."""
    try:
        return stop(orphans(where=where, look=look), where=where, look=look, kill=kill, sleep=sleep)
    except Exception:
        return []
