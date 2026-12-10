"""One run at a time on an app that has a fixed address, with the line made visible.

A command that serves on fixed ports (`make go` on 3002) cannot run twice. The runs take turns on a file lock. Beside the
lock, the run that holds it writes who it is and since when, and each run that waits writes a line of its own, so another
run, the Apps page and the failure text can say who has the ports, for how long, and who is waiting behind.
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import time
from pathlib import Path

from pokepod.domain.execution.app_failure import AppBusy

DEFAULT_WAIT = 600.0  # seconds a run waits for its turn
POLL = 3.0


def folder() -> Path:
    return Path(os.environ.get("POKEPOD_APP_LOCK_DIR") or Path(tempfile.gettempdir()) / "pokepod-app-lock")


def wait_seconds(environ: dict | None = None) -> float:
    raw = (os.environ if environ is None else environ).get("POKEPOD_APP_LOCK_WAIT", "")
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_WAIT
    return value if value > 0 else DEFAULT_WAIT


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def status(where: Path | None = None, clock=time.time) -> dict:
    """{"holder": {who, pid, for} | None, "waiting": [{who, pid, for}, ...]} in the order they will get the ports."""
    where = where or folder()
    now = clock()
    holder = _read(where / "holder.json")
    if holder and not _alive(int(holder.get("pid", 0))):
        holder = None
    waiting = []
    if (where / "waiting").is_dir():
        for f in (where / "waiting").glob("*.json"):
            w = _read(f)
            if w and _alive(int(w.get("pid", 0))):
                waiting.append(w)
    waiting.sort(key=lambda w: w.get("since", 0))
    show = lambda r: {"who": r.get("who", ""), "pid": r.get("pid"), "for": max(0, now - float(r.get("since", now)))}
    return {"holder": show(holder) if holder else None, "waiting": [show(w) for w in waiting]}


class AppLock:
    def __init__(self, who: str, *, where: Path | None = None, clock=time.time, sleep=time.sleep, pid: int | None = None):
        self._who, self._where = who, where or folder()
        self._clock, self._sleep, self._pid = clock, sleep, pid if pid is not None else os.getpid()
        self._fd = None

    def acquire(self, wait: float | None = None) -> None:
        wait = wait_seconds() if wait is None else wait
        self._where.mkdir(parents=True, exist_ok=True)
        (self._where / "waiting").mkdir(exist_ok=True)
        started = self._clock()
        mine = self._where / "waiting" / f"{self._pid}-{id(self)}.json"
        fd = open(self._where / "lock", "w")
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    pass
                mine.write_text(json.dumps({"who": self._who, "pid": self._pid, "since": started}))
                if self._clock() - started >= wait:
                    now = status(self._where, self._clock)
                    order = [w["pid"] for w in now["waiting"]]
                    place = order.index(self._pid) + 1 if self._pid in order else len(order) + 1
                    raise AppBusy(now["holder"], self._clock() - started, place, len(order))
                self._sleep(POLL)
        except BaseException:
            fd.close()
            mine.unlink(missing_ok=True)
            raise
        mine.unlink(missing_ok=True)
        (self._where / "holder.json").write_text(json.dumps({"who": self._who, "pid": self._pid, "since": self._clock()}))
        self._fd = fd

    def release(self) -> None:
        if self._fd is None:
            return
        (self._where / "holder.json").unlink(missing_ok=True)
        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            self._fd.close()
        except OSError:
            pass
        self._fd = None
