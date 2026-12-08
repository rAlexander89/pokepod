"""The one place telemetry leaves the machine: JSON POSTs over HTTPS (plain HTTP only to this machine). One asks the
server for a token, and one sends a record with it."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from pokepod.domain.execution.prediction import TelemetryRejected

LOCAL = ("localhost", "127.0.0.1", "::1")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # the payload goes to the address that is set, never on to another


def _post(address: str, body: dict, headers: dict, timeout: float) -> bytes:
    parts = urlsplit(address)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOCAL):
        raise ValueError("the telemetry address must be https")
    request = urllib.request.Request(address, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "pokepod", **headers})
    with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout) as response:
        return response.read(4096)


def fetch_token(endpoint: str, timeout: float = 5.0) -> str:
    """A token the server will take one record with. Raises when there is none to be had."""
    token = json.loads(_post(endpoint.rstrip("/") + "/token", {}, {}, timeout)).get("token", "")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", token):
        raise ValueError("the server did not send a usable token")
    return token


def post_json(endpoint: str, payload: dict, token: str = "", timeout: float = 5.0) -> None:
    try:
        _post(endpoint, payload, {"X-Pokepod-Token": token} if token else {}, timeout)
    except urllib.error.HTTPError as e:
        if e.code in (400, 413):
            raise TelemetryRejected(str(e.code)) from None
        raise
