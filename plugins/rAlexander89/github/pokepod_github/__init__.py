"""GitHub, as a pokepod plugin. It imports only pokepod.plugin_api (and FastAPI, for the webhook route).

What it adds:
- the source-control port, under the name "github": pull requests, merges, CI runs, and jobs, through `gh`;
- the webhook route POST /webhooks/github: verifies GitHub's signature and wakes the auto loop.

The plugin is registered through the entry point `rAlexander89.github`, and described by pokepod-plugin.toml.
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import HTTPException, Request

from pokepod import plugin_api as api

from . import webhook
from .forge import GitHub

SECRET_ENV = "POKEPOD_GITHUB_WEBHOOK_SECRET"  # until plugin settings exist, the secret is read from the environment


def _forge(**kwargs: Any) -> GitHub:
    """The factory the core calls for the 'github' source control. The core may pass a runner (tests do)."""
    return GitHub(**kwargs)


class Plugin:
    manifest = api.Manifest(
        name="rAlexander89/github", version="0.1.0", api=">=0.1,<0.2",
        source="https://github.com/rAlexander89/pokepod-plugin-github",
        provides=("SourceControl",), settings_version=1)

    def register(self, host: api.Host) -> None:
        host.provide("SourceControl", "github", _forge)
        host.route("/webhooks/github", _webhook_route(host), methods=("POST",))


def _webhook_route(host: api.Host):
    async def github_hook(request: Request) -> dict[str, Any]:
        """GitHub says something changed: CI finished, a PR moved. Verify it, then check the forge now."""
        secret = os.environ.get(SECRET_ENV, "")
        body = await request.body()
        if not webhook.signature_ok(secret, body, request.headers.get("X-Hub-Signature-256")):
            raise HTTPException(403, "bad signature")
        event = request.headers.get("X-GitHub-Event", "")
        if webhook.is_relevant(event):
            host.wake()
        return {"ok": True, "event": event}

    return github_hook
