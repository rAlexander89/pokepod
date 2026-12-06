"""The UI API, version 1: JSON for any client that can make HTTP calls. Reads are open to whatever can reach the
server, which binds to 127.0.0.1. Writes need the API token, and are refused when no token is configured.

The OpenAPI description is generated and served at /openapi.json. Clients in any language can be generated from it.
"""

from __future__ import annotations

import secrets
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from pokepod.bootstrap import Actor, DEFAULT_WORKFLOW_ID, PLUGIN_API_VERSION, Container, Item, ItemRef, core_version
from pokepod.domain.board.errors import BoardError

PREFIX = "/api/v1"


class TransitionBody(BaseModel):
    state: str
    reason: str = ""


def _item_json(item: Item) -> dict[str, Any]:
    return {"workflow_id": item.ref.workflow_id, "key": item.ref.key, "title": item.title,
            "state": item.state, "fields": dict(item.fields)}


def mount_api(app: FastAPI, container: Container, token: str | None) -> None:
    def require_token(authorization: str | None) -> None:
        if not token:
            raise HTTPException(status_code=403, detail="writes are off: no API token is configured")
        given = (authorization or "").removeprefix("Bearer ").strip()
        if not secrets.compare_digest(given, token):
            raise HTTPException(status_code=401, detail="a valid bearer token is required")

    @app.get(f"{PREFIX}/version", tags=["meta"])
    def version() -> dict[str, str]:
        return {"api": "1", "plugin_api": PLUGIN_API_VERSION, "core": core_version()}

    @app.get(f"{PREFIX}/items", tags=["items"])
    def list_items(workflow: str = DEFAULT_WORKFLOW_ID) -> list[dict[str, Any]]:
        with container.session() as s:
            return [_item_json(i) for i in s.items().list_items(workflow, {})]

    @app.get(f"{PREFIX}/items/{{key}}", tags=["items"])
    def get_item(key: str, workflow: str = DEFAULT_WORKFLOW_ID) -> dict[str, Any]:
        with container.session() as s:
            item = s.items().get_item(ItemRef(workflow, key))
        if item is None:
            raise HTTPException(status_code=404, detail=f"no item {key} in workflow {workflow}")
        return _item_json(item)

    @app.get(f"{PREFIX}/workflow", tags=["workflow"])
    def get_workflow() -> list[dict[str, Any]]:
        """The workflow as the code defines it: every stage in order, who runs it, and the moves that leave it."""
        from pokepod.application.delivery import workflow
        return workflow.describe()

    @app.get(f"{PREFIX}/notifications", tags=["notifications"])
    def open_notices() -> list[dict[str, Any]]:
        return container.notices().open_notices()

    @app.post(f"{PREFIX}/notifications/{{notice_id}}/acknowledge", tags=["notifications"])
    def acknowledge(notice_id: int, authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_token(authorization)
        if not container.notices().acknowledge(notice_id):
            raise HTTPException(status_code=404, detail=f"no open notice {notice_id}")
        return {"acknowledged": notice_id}

    @app.post(f"{PREFIX}/items/{{key}}/transition", tags=["items"])
    def transition(key: str, body: TransitionBody,
                   authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_token(authorization)
        with container.session() as s:
            try:
                # a write through the API is the person at the UI, so it acts as the user actor
                s.tickets.move_stage(key, body.state, Actor.USER, body.reason or "moved through the API")
            except BoardError as e:
                raise HTTPException(status_code=409, detail=str(e))
            item = s.items().get_item(ItemRef(DEFAULT_WORKFLOW_ID, key))
        return _item_json(item)
