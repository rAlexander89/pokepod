"""Starting a project's app the same way everywhere, and saying why it did not start.

A start command never gets to wait for a person: its stdin is closed and its environment says it is not interactive
(`CI=1`, no colour, a dumb terminal), so a prompt fails fast with its own text instead of hanging until the timeout. When
the app does not answer, the error says what ran, whether the process exited (and with what code) or was still running,
the last lines it printed, and whether it looked like it was asking something.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from pokepod.domain.shared import start_error
from pokepod.domain.execution.app_failure import AppStartFailure

TAIL_LINES = 20
QUIET_SECONDS = 15  # still running and silent for this long is called out as silent
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ASKING = re.compile(r"(\?|:|\(y/n\)|\[y/N\]|\[Y/n\])\s*$", re.I)


StartFailure = AppStartFailure  # defined in the domain so the application layer can name it


def environment(base: dict | None = None, port: int | None = None) -> dict:
    """The environment a start command runs in: not a terminal, so tools that ask questions fail instead of waiting."""
    env = dict(os.environ if base is None else base)
    env.update({"CI": "1", "TERM": "dumb", "NO_COLOR": "1", "FORCE_COLOR": "0", "NONINTERACTIVE": "1",
                "DEBIAN_FRONTEND": "noninteractive", "ASTRO_TELEMETRY_DISABLED": "1", "NEXT_TELEMETRY_DISABLED": "1"})
    if port is not None:
        env["PORT"] = str(port)
    return env


def launch(argv: list[str], *, cwd: Path, env: dict, log_fd: int) -> subprocess.Popen:
    """Start in its own process group with stdin closed and output going to the log."""
    return subprocess.Popen(argv, cwd=cwd, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                            stdout=log_fd, stderr=subprocess.STDOUT)


def tail(log_path: str, lines: int = TAIL_LINES) -> str:
    """The last lines it printed, with colour codes taken out."""
    try:
        text = _ANSI.sub("", Path(log_path).read_text(errors="replace"))
    except OSError:
        return ""
    return "\n".join(text.rstrip("\n").splitlines()[-lines:])


def _asking(text: str) -> bool:
    """A last line that ends in a question or a colon, as a prompt does, without anything printed after it."""
    last = text.rstrip().splitlines()[-1].strip() if text.strip() else ""
    return bool(last) and bool(_ASKING.search(last)) and len(last) < 200


def _whole(log_path: str) -> str:
    try:
        return Path(log_path).read_text(errors="replace")[-200_000:]
    except OSError:
        return ""


def explain(command: str, *, exit_code: int | None, log_path: str, waited: float, url: str, quiet_for: float,
            secrets=()) -> StartFailure:
    """The failure for a command that did not answer: what ran, what happened to it, and the line of its log that says what
    is wrong, before the last lines it printed."""
    shown = start_error.clean(tail(log_path), secrets)
    found = start_error.find(_whole(log_path), secrets)
    if exit_code is None and found and found.kind in (start_error.MISSING_VAR, start_error.EXPIRED_LOGIN,
                                                      start_error.PORT_IN_USE, start_error.WRONG_SCRIPT):
        state, what = "reported", "is still running but has already printed the error that stops the app"
    elif exit_code is not None:
        state = "asking" if _asking(shown) else "exited"
        what = f"exited with code {exit_code}" + (" after asking for input, which cannot be answered here"
                                                  if state == "asking" else "")
    elif _asking(shown):
        state, what = "asking", "was still running and looks like it is waiting for an answer to a question"
    elif not shown.strip():
        state, what = "silent", f"was still running but printed nothing in {int(waited)}s and never listened"
    else:
        state = "silent" if quiet_for >= QUIET_SECONDS else "slow"
        what = (f"was still running after {int(waited)}s but did not answer at {url}"
                + (f" and printed nothing for the last {int(quiet_for)}s" if state == "silent" else ""))
    body = shown if shown.strip() else "(it printed nothing)"
    lead = f"\nThe line that says why: {found.line}" if found else ""
    message = (f"the app did not start: `{command}` {what}{lead}\n"
               f"The last {TAIL_LINES} lines it printed:\n{body}")
    return StartFailure(message, command=command, state=state, exit_code=exit_code, tail=shown, finding=found.as_dict() if found else None)


def wait_for(proc: subprocess.Popen, url: str, *, command: str, log_path: str, timeout: float, settle: float = 0.0,
             clock=time.time, sleep=time.sleep, probe=None, secrets=()) -> None:
    """Return when `url` answers; raise StartFailure when the process exits first or the time runs out. The process is
    stopped on failure only by the caller. `settle` waits and asks again, for an address that must stay up."""
    probe = probe or _answers(url)
    began = clock()
    deadline = began + timeout
    last_size, last_change = -1, began
    while clock() < deadline:
        code = proc.poll()
        if code is not None:
            raise explain(command, exit_code=code, log_path=log_path, waited=clock() - began, url=url, quiet_for=0,
                          secrets=secrets)
        try:
            probe()
            if settle:
                sleep(settle)
                probe()
            return
        except Exception:
            size = _size(log_path)
            if size != last_size:
                last_size, last_change = size, clock()
                if start_error.fatal(_whole(log_path)):  # it has said what is wrong: no reason to wait out the clock
                    raise explain(command, exit_code=proc.poll(), log_path=log_path, waited=clock() - began, url=url,
                                  quiet_for=0, secrets=secrets)
            sleep(0.5)
    raise explain(command, exit_code=proc.poll(), log_path=log_path, waited=clock() - began, url=url,
                  quiet_for=clock() - last_change, secrets=secrets)


def _answers(url: str):
    """Any HTTP reply means the server is up, even a 500: whether the page renders is a separate question (app_probe)."""
    def ask() -> None:
        try:
            urllib.request.urlopen(url + "/", timeout=2).close()
        except urllib.error.HTTPError:
            return
    return ask


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0
