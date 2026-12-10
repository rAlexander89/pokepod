"""A browser session the person made once, for QA to reuse (single sign-on, a second factor, anything Pokepod must not type).

`pokepod app signin NAME` opens a real browser window; the person signs in however the app wants; Pokepod saves the browser's
cookies to a file on this machine that only the person can read (mode 0600) and never prints, logs or copies into a note. QA
loads the cookies of the app's own address into its browser and its HTTP client. The file is the credential: it is kept
outside the repo, next to the board's database, and removed with `pokepod app signin NAME --forget`.

Cookies only: an app that keeps its session in the page's local storage (and not in a cookie) is not carried by this yet.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
_NAME = re.compile(r"[\w.-]{1,40}")


def path_for(data_dir, app: str) -> Path:
    if not _NAME.fullmatch(app or ""):
        raise ValueError("an app name is letters, digits, dots, dashes or underscores")
    return Path(data_dir) / "sessions" / f"{app}.json"


def save(path: Path, state: dict) -> int:
    """Write the browser's saved state where only the person can read it. Returns how many cookies it holds."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"cookies": list(state.get("cookies", [])), "saved_at": int(time.time())}, f)
    path.chmod(0o600)
    return len(state.get("cookies", []))


def load(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("cookies"), list) else None


def forget(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except OSError:
        return False


def _host_matches(domain: str, base_host: str) -> bool:
    domain = (domain or "").lstrip(".").lower()
    base_host = (base_host or "").lower()
    if not domain:
        return True
    if domain in _LOOPBACK and base_host in _LOOPBACK:  # localhost and 127.0.0.1 are the same machine for a dev app
        return True
    return base_host == domain or base_host.endswith("." + domain)


def cookies_for(state: dict | None, base_url: str, now: float | None = None) -> list[dict]:
    """The saved cookies that belong to the app at `base_url` and have not expired."""
    host = urlsplit(base_url).hostname or ""
    now = time.time() if now is None else now
    out = []
    for c in (state or {}).get("cookies", []):
        if not isinstance(c, dict) or not c.get("name") or not _host_matches(c.get("domain", ""), host):
            continue
        expires = c.get("expires", -1)
        if isinstance(expires, (int, float)) and expires > 0 and expires < now:
            continue
        out.append(c)
    return out


def status(state: dict | None, base_url: str, now: float | None = None) -> str:
    """none (no session saved), expired (every cookie for this app is past its date, or there are none), or saved."""
    if not state:
        return "none"
    return "saved" if cookies_for(state, base_url, now) else "expired"


def summary(state: dict | None, now: float | None = None) -> dict:
    """{state: none | saved | expired, saved_at, cookies} for the Apps page: whether a session is saved and whether any of it is
    still good, without saying anything about what is in it."""
    if not state:
        return {"state": "none", "saved_at": 0, "cookies": 0}
    now = time.time() if now is None else now
    live = [c for c in state.get("cookies", []) if isinstance(c, dict) and not (
        isinstance(c.get("expires"), (int, float)) and 0 < c["expires"] < now)]
    return {"state": "saved" if live else "expired", "saved_at": int(state.get("saved_at", 0) or 0), "cookies": len(live)}


def into_jar(jar: http.cookiejar.CookieJar, cookies: list[dict], base_url: str) -> int:
    """Put these cookies into an HTTP client's jar as if the app at `base_url` had set them. Returns how many."""
    host = urlsplit(base_url).hostname or "127.0.0.1"
    n = 0
    for c in cookies:
        expires = c.get("expires", -1)
        jar.set_cookie(http.cookiejar.Cookie(
            version=0, name=c["name"], value=str(c.get("value", "")), port=None, port_specified=False, domain=host,
            domain_specified=True, domain_initial_dot=False, path=c.get("path") or "/", path_specified=True,
            secure=False, expires=int(expires) if isinstance(expires, (int, float)) and expires > 0 else None, discard=expires in (-1, None),
            comment=None, comment_url=None, rest={}))
        n += 1
    return n


def sign_in_once(url: str, browse=None) -> dict:
    """Open a real browser at `url`, let the person sign in, and return the browser's saved state. `browse(url)` is the
    browser (a fake in tests); the default opens a visible Chromium and waits for the person to press Enter in the terminal."""
    return (browse or _browse)(url)


def _browse(url: str) -> dict:
    from playwright.sync_api import sync_playwright  # only this needs a browser

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        try:
            ctx = browser.new_context()
            ctx.new_page().goto(url)
            input("Sign in in the browser window (single sign-on and a second factor work there), then press Enter here. ")
            return ctx.storage_state()
        finally:
            browser.close()
