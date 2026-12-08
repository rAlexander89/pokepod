"""The one place telemetry leaves the machine: JSON POSTs over HTTPS (plain HTTP only to this machine). This copy gets a
random id once, asks for a token with it, and sends a record with both."""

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


def _given(address: str, field: str, headers: dict, timeout: float) -> str:
    """A random string the server hands out, under `field`. TelemetryRejected when it refuses what was shown."""
    try:
        value = json.loads(_post(address, {}, headers, timeout)).get(field, "")
    except urllib.error.HTTPError as e:
        if e.code == 400:
            raise TelemetryRejected(str(e.code)) from None
        raise
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", value):
        raise ValueError(f"the server did not send a usable {field}")
    return value


def register(endpoint: str, timeout: float = 5.0) -> str:
    """A random id for this copy. Nothing about the machine or the person is sent to get it."""
    return _given(endpoint.rstrip("/") + "/instance", "instance", {}, timeout)


def deactivate(endpoint: str, instance: str, timeout: float = 5.0) -> None:
    """Tell the server this id is not to work again."""
    _post(endpoint.rstrip("/") + "/instance/off", {}, {"X-Pokepod-Instance": instance}, timeout)


def fetch_token(endpoint: str, instance: str, timeout: float = 5.0) -> str:
    """A token the server will take one record with, from this copy."""
    return _given(endpoint.rstrip("/") + "/token", "token", {"X-Pokepod-Instance": instance}, timeout)


def post_json(endpoint: str, payload: dict, token: str = "", instance: str = "", timeout: float = 5.0) -> None:
    headers = {name: value for name, value in (("X-Pokepod-Token", token), ("X-Pokepod-Instance", instance)) if value}
    try:
        _post(endpoint, payload, headers, timeout)
    except urllib.error.HTTPError as e:
        if e.code in (400, 413):
            raise TelemetryRejected(str(e.code)) from None
        raise
