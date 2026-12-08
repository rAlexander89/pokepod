"""The one place telemetry leaves the machine: a JSON POST over HTTPS (plain HTTP only to this machine)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from pokepod.domain.execution.prediction import TelemetryRejected

LOCAL = ("localhost", "127.0.0.1", "::1")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # the payload goes to the address that is set, never on to another


def post_json(endpoint: str, payload: dict, timeout: float = 5.0) -> None:
    parts = urlsplit(endpoint)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOCAL):
        raise ValueError("the telemetry address must be https")
    request = urllib.request.Request(endpoint, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "pokepod"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout):
            pass
    except urllib.error.HTTPError as e:
        if e.code in (400, 413):
            raise TelemetryRejected(str(e.code)) from None
        raise
