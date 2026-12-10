"""What a request carried, read before its handler runs, so the handler can be a plain `def`.

A plain `def` handler runs in a worker thread. An `async def` one runs on the server's event loop, where blocking work stops
every other page and Playwright's sync API (the headless browser) refuses to start (#152)."""

from __future__ import annotations

from fastapi import Request
from starlette.datastructures import FormData


async def posted_form(request: Request) -> FormData:
    return await request.form()


async def posted_body(request: Request) -> bytes:
    return await request.body()
