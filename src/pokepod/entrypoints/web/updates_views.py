"""Routes for Settings > Updates. Opening the page makes no request; Check now does. The steps are shown before they can be run,
and running them takes the typed word."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.datastructures import FormData

from pokepod.entrypoints.web.forms import posted_form
from pokepod.bootstrap import Container
from pokepod.domain.workspace.update_plan import CONFIRM_WORD
from pokepod.entrypoints.web.rendering import render
from pokepod.entrypoints.web.viewmodels.updates import UpdatesViewModel


def mount_updates(app: FastAPI, container: Container) -> None:
    @app.get("/settings/updates", response_class=HTMLResponse)
    def updates_page(request: Request, plan: str = "", msg: str = ""):
        return render(request, UpdatesViewModel.load(container, plan=plan == "1", message=msg[:400]))

    @app.post("/settings/updates/check")
    def updates_check():
        found = container.look_for_update()
        said = f"Could not check: {found.error}" if found.error else "Checked."
        return RedirectResponse(f"/settings/updates?msg={quote(said)}", status_code=303)

    @app.post("/settings/updates/daily")
    def updates_daily(request: Request, form: FormData = Depends(posted_form)):
        poller = container.scheduler().pollers["updates"]
        poller.set_enabled(form.get("daily") == "yes")
        return RedirectResponse("/settings/updates", status_code=303)

    @app.post("/settings/updates/run")
    def updates_run(request: Request, form: FormData = Depends(posted_form)):
        if str(form.get("confirm", "")).strip().lower() != CONFIRM_WORD:
            return RedirectResponse(f"/settings/updates?plan=1&msg={quote('Nothing was changed: type ' + CONFIRM_WORD + ' to confirm.')}", status_code=303)
        _ok, said = container.start_update(str(form.get("to", "")))
        return RedirectResponse(f"/settings/updates?msg={quote(said)}", status_code=303)
