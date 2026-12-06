"""Routes for the Settings page. The boxes come from the plugins; the core only draws them and hands the values back."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from pokepod.bootstrap import Container
from pokepod.entrypoints.web.rendering import render
from pokepod.entrypoints.web.viewmodels.settings import SettingsViewModel


def mount_settings(app: FastAPI, container: Container) -> None:
    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, msg: str = "", failed: int = 0):
        return render(request, SettingsViewModel.load(container, msg[:300], bool(failed)))

    @app.post("/settings/save")
    async def save_settings(request: Request):
        form = await request.form()
        box = next((b for b in container.plugins.registry.settings_boxes if b.key == form.get("box")), None)
        if box is None:
            return RedirectResponse(f"/settings?failed=1&msg={quote('that settings box does not exist')}", status_code=303)
        values = {f.name: str(form.get(f.name, "")) for f in box.fields}  # only the fields the box declared
        try:
            message = box.save(values) or "Saved."
            failed = 0
        except Exception as e:  # a refusal from the plugin: show why, keep nothing
            message, failed = str(e) or "Not saved.", 1
        return RedirectResponse(f"/settings?msg={quote(message[:300])}&failed={failed}", status_code=303)
