"""Start a project's app once to prove its command works: wait for the address, take a first screenshot, stop it.

Used where a person chooses or checks an app command (init, Settings, doctor). It starts the command the way agents will:
stdin closed, not a terminal, a free port in `{port}` and `PORT`. The screenshot is best effort; a missing browser never
makes a working app look broken.
"""

from __future__ import annotations

import os
import shlex
import signal
import socket
import tempfile
from pathlib import Path

from pokepod.adapters.env import app_start


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def screenshot(url: str, out: Path) -> str:
    """A PNG of the page at `url`, or "" when no browser could take it."""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.goto(url, wait_until="load", timeout=15000)
                page.screenshot(path=str(out))
            finally:
                browser.close()
        return str(out)
    except Exception:
        return ""


def prove(command: str, *, repo: str, url: str = "", timeout: float = 60.0, shoot=screenshot,
          start=app_start) -> dict:
    """{ok, url, command, message, tail, screenshot, state}. With no `{port}` in the command and an address given, that
    address is the one waited for. Nothing is left running."""
    command = command.strip()
    if not command:
        return {"ok": False, "url": "", "command": "", "message": "no command to start", "tail": "", "screenshot": "",
                "state": "none"}
    repo = os.path.expanduser(repo)
    fixed = bool(url) and "{port}" not in command
    port = None if fixed else _free_port()
    address = url.rstrip("/") if fixed else f"http://127.0.0.1:{port}"
    fd, log = tempfile.mkstemp(prefix="pokepod-prove-", suffix=".log")
    try:
        proc = start.launch(shlex.split(command.replace("{port}", str(port or ""))), cwd=Path(repo),
                            env=start.environment(port=port), log_fd=fd)
    except (OSError, ValueError) as e:
        os.close(fd)
        return {"ok": False, "url": address, "command": command, "message": f"could not start `{command}`: {e}", "tail": "",
                "screenshot": "", "state": "exited"}
    os.close(fd)
    try:
        start.wait_for(proc, address, command=command, log_path=log, timeout=timeout)
        shot = shoot(address, Path(tempfile.mkdtemp(prefix="pokepod-prove-")) / "app.png")
        return {"ok": True, "url": address, "command": command, "message": f"answered at {address}", "tail": start.tail(log),
                "screenshot": shot, "state": "answered"}
    except app_start.StartFailure as e:
        return {"ok": False, "url": address, "command": command, "message": str(e), "tail": e.tail, "screenshot": "",
                "state": e.state}
    finally:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
