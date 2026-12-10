"""Running what the resolution flow asks: read-only probes to investigate, and a fix the person approved.

A probe runs only a command on the allow-list (`resolve_evidence.allowed`); anything else is refused before a process starts.
A fix runs with stdin closed, in the repo, with this process's environment, and what it prints is returned for the caller to
redact. `start` leaves a command running (a browser sign-in, Docker Desktop) and says only whether it started.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Callable

from pokepod.domain.workspace import resolve_evidence as evidence

_POKEPOD = [sys.executable, "-c", "import sys; from pokepod.entrypoints.cli import main; sys.exit(main(sys.argv[1:]))"]


def _argv(argv: tuple[str, ...]) -> list[str]:
    """`pokepod ...` and `python ...` mean this install's own, not whatever is first on PATH."""
    head = argv[0]
    if head == "pokepod":
        return _POKEPOD + list(argv[1:])
    if head in ("python", "python3"):
        return [sys.executable] + list(argv[1:])
    return list(argv)


class ReadOnlyProbe:
    """Runs one allowed read-only command. An AWS identity check keeps only its exit code and first error line: who you are is
    not needed to say whether the login is live."""

    def __init__(self, cwd: Callable[[], str] = lambda: "", timeout: float = 20.0):
        self._cwd, self._timeout = cwd, timeout

    def __call__(self, argv: tuple[str, ...]) -> dict:
        name = evidence.allowed(argv)
        if not name:
            return {"code": 126, "out": "that is not a read-only command Pokepod investigates with"}
        try:
            p = subprocess.run(list(argv), capture_output=True, text=True, timeout=self._timeout, check=False, stdin=subprocess.DEVNULL,
                               cwd=self._cwd() or None, env=_env())
        except FileNotFoundError:
            return {"code": 127, "out": f"{argv[0]} is not installed"}
        except subprocess.TimeoutExpired:
            return {"code": 124, "out": f"{argv[0]} did not answer in {int(self._timeout)} s"}
        if name == "aws_identity":
            first = next((ln for ln in (p.stderr or "").splitlines() if ln.strip()), "")
            return {"code": p.returncode, "out": "" if p.returncode == 0 else first}
        return {"code": p.returncode, "out": ((p.stdout or "") + (p.stderr or ""))[:2000]}


class FixRunner:
    def __init__(self, cwd: Callable[[], str] = lambda: ""):
        self._cwd = cwd

    def run(self, argv: tuple[str, ...], timeout: float = 180.0) -> dict:
        try:
            p = subprocess.run(_argv(argv), capture_output=True, text=True, timeout=timeout, check=False,
                               stdin=subprocess.DEVNULL, cwd=self._cwd() or None, env=_env())
        except FileNotFoundError:
            return {"code": 127, "out": f"{argv[0]} is not installed on this machine"}
        except subprocess.TimeoutExpired:
            return {"code": 124, "out": f"{argv[0]} did not finish in {int(timeout)} s"}
        return {"code": p.returncode, "out": (p.stdout or "") + (p.stderr or "")}

    def start(self, argv: tuple[str, ...]) -> dict:
        try:
            subprocess.Popen(_argv(argv), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             cwd=self._cwd() or None, env=_env(), start_new_session=True)
        except FileNotFoundError:
            return {"code": 127, "out": f"{argv[0]} is not installed on this machine"}
        except OSError as e:
            return {"code": 1, "out": str(e)}
        return {"code": 0, "out": ""}


def _env() -> dict:
    return dict(os.environ)
