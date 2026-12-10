"""Start a project's app once to prove its command works: wait for the address, take a first screenshot, stop it.

Used where a person chooses or checks an app command (init, Settings, doctor). It starts the command the way agents will:
stdin closed, not a terminal, a free port in `{port}` and `PORT`. The screenshot is best effort; a missing browser never
makes a working app look broken.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from pokepod.adapters.env import app_start
from pokepod.domain.workspace import app_boot, app_render


log = logging.getLogger(__name__)

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect to a sign-in page is an answer to read, not a page to follow


def fetch(url: str):
    """(status, first part of the body, Location) of one page, redirects not followed; None when nothing came back."""
    try:
        with urllib.request.build_opener(_NoRedirect).open(url, timeout=10) as r:
            return r.status, r.read(4000).decode("utf-8", "replace"), r.headers.get("Location", "")
    except urllib.error.HTTPError as e:
        return e.code, e.read(4000).decode("utf-8", "replace"), e.headers.get("Location", "")
    except Exception:
        return None


def render_check(address: str, route: str, log_text: str, get=fetch) -> dict | None:
    """Fetch the home page and the route the feature lives at; the first that is not a page is the failure. None when
    the pages could not be fetched at all (that proves nothing)."""
    for path in dict.fromkeys(["/", route if route.startswith("/") else ""]):
        if not path:
            continue
        got = get(address + path)
        if got is None:
            return None
        verdict = app_render.classify(got[0], got[1], log_text, got[2])
        if not verdict["ok"]:
            return {**verdict, "path": path, "status": got[0], "page": got[1][:600]}
    return {"ok": True, "cause": "", "needs": "", "ask": ""}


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
    except Exception as e:
        log.warning("no screenshot of %s: %s", url, e)
        return ""


def prove(command: str, *, repo: str, url: str = "", timeout: float | None = None, shoot=screenshot,
          start=app_start, route: str = "", get=fetch, saved: int = 0, recorded: int = 0, root: str = "",
          prepare=None) -> dict:
    """{ok, url, command, message, tail, screenshot, state}. With no `{port}` in the command and an address given, that
    address is the one waited for. Nothing is left running. `timeout` is how long to wait; left out, it comes from what the
    command is (a slow boot like `sst bind` gets longer) and from what is saved or recorded for the app."""
    command = command.strip()
    if not command:
        return {"ok": False, "url": "", "command": "", "message": "no command to start", "tail": "", "screenshot": "",
                "state": "none"}
    repo = os.path.expanduser(repo)
    fixed = bool(url) and "{port}" not in command
    if timeout is None:
        timeout = app_boot.budget(command, fixed=fixed, saved=saved, recorded=recorded)
    port = None if fixed else _free_port()
    address = url.rstrip("/") if fixed else f"http://127.0.0.1:{port}"
    if callable(prepare):  # a build the app needs first (a package it imports, built into dist), made before the start
        try:
            prepare(repo)
        except app_start.StartFailure as e:
            return {"ok": False, "url": address, "command": command, "message": str(e), "tail": e.tail, "screenshot": "",
                    "state": e.state, "finding": e.finding}
    fd, log = tempfile.mkstemp(prefix="pokepod-prove-", suffix=".log")
    try:
        proc = start.launch(app_start.argv(app_start.under_wanted_node(command.replace("{port}", str(port or "")), repo, root)),
                            cwd=Path(repo),
                            env=start.environment(port=port), log_fd=fd)
    except (OSError, ValueError) as e:
        os.close(fd)
        return {"ok": False, "url": address, "command": command, "message": f"could not start `{command}`: {e}", "tail": "",
                "screenshot": "", "state": "exited"}
    os.close(fd)
    try:
        booted = start.wait_for(proc, address, command=command, log_path=log, timeout=timeout)
        seen = render_check(address, route, start.tail(log), get)
        if seen is not None and not seen["ok"]:  # it answered, but a page of it did not render
            excerpt = seen["page"].strip()[:400]
            return {"ok": False, "url": address, "command": command, "state": "broken", "cause": seen["cause"],
                    "needs": seen["needs"], "tail": start.tail(log), "screenshot": "",
                    "message": f"The app answered at {address}, but {seen['path']} came back as HTTP {seen['status']}.\n"
                               f"{seen['ask']}" + (f"\nThe page said: {excerpt}" if excerpt else "")}
        shot = shoot(address, Path(tempfile.mkdtemp(prefix="pokepod-prove-")) / "app.png")
        return {"ok": True, "url": address, "command": command, "message": f"answered at {address}", "tail": start.tail(log),
                "screenshot": shot, "state": "answered", "cause": "", "needs": "",
                "seconds": int(booted) if isinstance(booted, (int, float)) else 0}
    except app_start.StartFailure as e:
        return {"ok": False, "url": address, "command": command, "message": str(e), "tail": e.tail, "screenshot": "",
                "state": e.state, "finding": e.finding}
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


def _short(command: str) -> str:
    """`pnpm --filter x run dev --port {port}` as `dev`: the script is what a person recognises."""
    from pokepod.domain.workspace import app_alternatives
    return app_alternatives.short(command)


def prove_candidates(found: list[dict], *, repo: str, checks, route: str = "", url: str = "", prove_one=None, **kw) -> dict:
    """Try the candidates for one app in order, the demoted ones too, until one renders. A candidate with a prerequisite the
    person has to fix (a cloud login, Docker) is not started: it is reported with the fix and the next one is tried.

    {ok, worked, tried: [{command, short, state, said, fix}], summary, last, offer_untestable}. `offer_untestable` is true
    only when every candidate and every prerequisite was looked at and none worked."""
    from pokepod.domain.workspace import app_prereqs
    prove_one = prove_one or prove
    tried: list[dict] = []
    last: dict | None = None
    for cand in found:
        rows = checks(cand)
        todo = app_prereqs.unmet(rows)
        if todo:
            tried.append({"command": cand["command"], "short": _short(cand["command"]), "state": "prerequisite",
                          "said": "; ".join(r["label"] for r in todo), "fix": app_prereqs.ask(rows)})
            continue
        result = prove_one(cand["command"], repo=repo, url=url, route=route, **kw)
        last = result
        if result["ok"]:
            tried.append({"command": cand["command"], "short": _short(cand["command"]), "state": "worked", "said": "", "fix": ""})
            return {"ok": True, "worked": cand["command"], "tried": tried, "last": result, "offer_untestable": False,
                    "summary": _summary(tried)}
        cause = result.get("cause") or ""
        said = {"cloud": "needs cloud bindings", "login": "asks for a sign-in"}.get(cause) or (result.get("message", "").split("\n")[0][:120])
        tried.append({"command": cand["command"], "short": _short(cand["command"]), "state": result.get("state", "failed"),
                      "said": said, "fix": ""})
    return {"ok": False, "worked": "", "tried": tried, "last": last, "offer_untestable": bool(tried),
            "summary": _summary(tried)}


def _summary(tried: list[dict]) -> str:
    parts = []
    for t in tried:
        if t["state"] == "worked":
            parts.append(f"`{t['short']}` renders")
        elif t["state"] == "prerequisite":
            parts.append(f"`{t['short']}` is not tried yet: {t['fix'] or t['said']}")
        else:
            parts.append(f"`{t['short']}` {('does not work: ' + t['said']) if t['said'] else 'did not start'}")
    return "; ".join(parts) + ("." if parts else "")
