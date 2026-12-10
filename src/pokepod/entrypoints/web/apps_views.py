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
        result = container.prove_app(given["command"], given["url"], given["route"], given["profile_ok"])
        return render(request, AppsViewModel.load(container, {**given, "replacing": form.get("replacing", ""),
                                                             "result": result}))

    @app.post("/settings/apps/try-all", response_class=HTMLResponse)
    async def try_every_way(request: Request):
        """Start each way the repo offers for this app, best first, and say which worked. Nothing is saved."""
        form = await request.form()
        given = entry(form)
        tried = container.try_other_ways(given["root"], route=given["route"], url=given["url"])
        last = tried["last"] or {"ok": False, "message": tried["summary"], "needs": "", "screenshot": ""}
        return render(request, AppsViewModel.load(container, {**given, "command": tried["worked"] or given["command"],
                                                             "replacing": form.get("replacing", ""),
                                                             "result": {**last, "all": tried}}))

    @app.post("/settings/apps/switch")
    async def switch_app(request: Request):
        """The reviewed way: start the new command, and save it only when the person pressed this and the app rendered."""
        form = await request.form()
        given = entry(form)
        result = container.prove_app(given["command"], given["url"], given["route"], given["profile_ok"])
        if not result["ok"]:
            return render(request, AppsViewModel.load(container, {**given, "replacing": given["name"], "result": result}))
        container.upsert_app(given, replacing=given["name"])
        return RedirectResponse(f"/settings/apps?msg={quote('Switched. The next run starts it this way.')}", status_code=303)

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
