"""Only this app's own pages may change anything.

The app has no sign-in and listens on this machine, so the browser is the way in: any web page can post a form to
127.0.0.1, and a page on a domain that is re-pointed at 127.0.0.1 can read the answers too. Two checks close both:

- The Host must be this machine by a name a public site cannot take over: an IP address, a name with no dot
  (localhost, the machine's own name), or *.localhost / *.local. Other names go in POKEPOD_ALLOWED_HOSTS.
- A request that changes something must not say it comes from somewhere else (Origin, Sec-Fetch-Site).

Webhooks are left out: they come from outside by design and each carries its own secret. Tools such as curl send
neither header and are not affected.
"""

from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def trusted_host(host: str, extra: str = "") -> bool:
    name = (urlsplit(f"//{host}").hostname or "").rstrip(".")
    if not name:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    allowed = {h.strip().lower() for h in extra.split(",") if h.strip()}
    return "." not in name or name.endswith((".localhost", ".local")) or name in allowed


def from_elsewhere(method: str, host: str, origin: str | None, fetch_site: str | None) -> bool:
    if method in SAFE_METHODS:
        return False
    if fetch_site in ("cross-site", "same-site"):
        return True
    return origin is not None and urlsplit(origin).netloc.lower() != host.lower()


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        if not request.url.path.startswith("/webhooks/"):
            host = request.headers.get("host", "")
            if not trusted_host(host, os.environ.get("POKEPOD_ALLOWED_HOSTS", "")):
                return PlainTextResponse("This address is not allowed. Add its name to POKEPOD_ALLOWED_HOSTS.", status_code=403)
            if from_elsewhere(request.method, host, request.headers.get("origin"), request.headers.get("sec-fetch-site")):
                return PlainTextResponse("Refused: this request came from another website.", status_code=403)
        return await call_next(request)
