"""Routes for the Apps page. Nothing here opens a board session: the Container does the work."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from pokepod.bootstrap import Container
from pokepod.entrypoints.web.rendering import render
from pokepod.entrypoints.web.viewmodels.apps import AppsViewModel, entry


def mount_apps(app: FastAPI, container: Container) -> None:
    @app.get("/settings/apps", response_class=HTMLResponse)
    def apps_page(request: Request, candidate: str = ""):
        return render(request, AppsViewModel.load(container, candidate=candidate))

    @app.post("/settings/apps/try", response_class=HTMLResponse)
    async def try_app(request: Request):
        """Start the app the way agents will, fetch its pages and say whether they rendered. Nothing is saved."""
        form = await request.form()
        given = entry(form)
        if not given["command"]:
            return render(request, AppsViewModel.load(container, message="There is no command to try. Type one."))
        result = container.prove_app(given["command"], given["url"], given["route"])
        return render(request, AppsViewModel.load(container, {**given, "replacing": form.get("replacing", ""),
                                                             "result": result}))

    @app.post("/settings/apps/save")
    async def save_app(request: Request):
        form = await request.form()
        given = entry(form)
        try:
            container.upsert_app(given, replacing=str(form.get("replacing", "")))
        except ValueError as e:
            return render(request, AppsViewModel.load(container, message=str(e)))
        return RedirectResponse(f"/settings/apps?msg={quote('Saved. The next run uses this app.')}", status_code=303)

    @app.post("/settings/apps/remove")
    async def remove_app(request: Request):
        form = await request.form()
        container.remove_app(str(form.get("name", "")))
        return RedirectResponse(f"/settings/apps?msg={quote('Removed.')}", status_code=303)

    @app.post("/settings/apps/skip")
    def skip_apps():
        container.skip_apps_setup()
        return RedirectResponse(f"/settings?msg={quote('Saved. Pokepod will not ask you to set up apps again.')}#project",
                                status_code=303)
