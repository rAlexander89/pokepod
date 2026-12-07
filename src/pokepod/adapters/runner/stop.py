"""Stopping the agent runs on one ticket, wherever they were started from.

A run is a `claude -p` process whose command line names the run's folder, `<runs dir>/runs/<KEY>/<role>-<time>/`. This
finds those processes by that and ends them, so a ticket whose pull request was merged or closed stops costing tokens
and touching the branch the moment pokepod sees it. Only a process named claude with the ticket's own run folder in
its arguments is touched.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Callable

Ps = Callable[[], str]


def _ps() -> str:
    return subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True, check=False).stdout


def runs_on(runs_dir: Path, key: str, ps: Ps = _ps) -> list[int]:
    """The process ids of the agent runs on this ticket."""
    marker = f"{Path(runs_dir)}/runs/{key}/"
    found = []
    for line in ps().splitlines():
        pid, _, args = line.strip().partition(" ")
        argv0 = args.split(" ", 1)[0]
        if pid.isdigit() and int(pid) != os.getpid() and os.path.basename(argv0) == "claude" and marker in args:
            found.append(int(pid))
    return found


def stop_runs(runs_dir: Path, key: str, ps: Ps = _ps, kill: Callable[[int, int], None] = os.kill,
              wait: float = 3.0, alive: Callable[[int], bool] | None = None) -> list[int]:
    """End the agent runs on a ticket: ask nicely, then insist. Returns the process ids it stopped."""
    pids = runs_on(runs_dir, key, ps)

    def up(pid: int) -> bool:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    check = alive or up
    for pid in pids:
        try:
            kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and any(check(p) for p in pids):
        time.sleep(0.1)
    for pid in pids:
        if check(pid):
            try:
                kill(pid, signal.SIGKILL)
            except OSError:
                pass
    return pids
