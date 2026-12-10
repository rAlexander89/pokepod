"""Routes for the Apps page. Nothing here opens a board session: the Container does the work."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.datastructures import FormData

from pokepod.entrypoints.web.forms import posted_form
from pokepod.bootstrap import Container
from pokepod.entrypoints.web.rendering import render
from pokepod.entrypoints.web.viewmodels.apps import AppsViewModel, entry


def mount_apps(app: FastAPI, container: Container) -> None:
    @app.get("/settings/apps", response_class=HTMLResponse)
    def apps_page(request: Request, candidate: str = "", msg: str = ""):
        return render(request, AppsViewModel.load(container, candidate=candidate, info=msg[:300]))

    @app.post("/settings/apps/try", response_class=HTMLResponse)
    def try_app(request: Request, form: FormData = Depends(posted_form)):
        """Start the app the way agents will, fetch its pages and say whether they rendered. Nothing is saved."""
        given = entry(form)
        if not given["command"]:
            return render(request, AppsViewModel.load(container, message="There is no command to try. Type one."))
        result = container.prove_app(given["command"], given["url"], given["route"], given["profile_ok"])
        return render(request, AppsViewModel.load(container, {**given, "replacing": form.get("replacing", ""),
                                                             "result": result}))

    @app.post("/settings/apps/try-all", response_class=HTMLResponse)
    def try_every_way(request: Request, form: FormData = Depends(posted_form)):
        """Start each way the repo offers for this app, best first, and say which worked. Nothing is saved."""
        given = entry(form)
        tried = container.try_other_ways(given["root"], route=given["route"], url=given["url"])
        last = tried["last"] or {"ok": False, "message": tried["summary"], "needs": "", "screenshot": ""}
        return render(request, AppsViewModel.load(container, {**given, "command": tried["worked"] or given["command"],
                                                             "replacing": form.get("replacing", ""),
                                                             "result": {**last, "all": tried}}))

    @app.post("/settings/apps/leftovers")
    def stop_leftovers():
        """Stop apps an earlier run started and left running. Only ones Pokepod recorded, checked again just before."""
        n = container.stop_leftovers()
        said = f"Stopped {n} app{'s' if n != 1 else ''} left running." if n else "Nothing was left running."
        return RedirectResponse(f"/settings/apps?msg={quote(said)}#runtime", status_code=303)

    @app.post("/settings/apps/env-check", response_class=HTMLResponse)
    def check_environment(request: Request):
        """Start the gateway the way an agent run does and list which names of the environment reach it. Names only."""
        return render(request, AppsViewModel.load(container, env_rows=container.env_diagnostic()))

    @app.post("/settings/apps/scout")
    def run_scout(request: Request, form: FormData = Depends(posted_form)):
        """Run the environment scout for one app, or each app. It tries in the background; the page shows its progress."""
        name = str(form.get("name", "")).strip() or None
        started = container.scout_desk().start(name, "manual")
        said = "The scout is looking. This page shows what it tries." if started else (
            "The scout is already running, or there is nothing to look at.")
        return RedirectResponse(f"/settings/apps?msg={quote(said)}#scout", status_code=303)

    @app.post("/settings/apps/scout/file")
    def decide_scout_file(request: Request, form: FormData = Depends(posted_form)):
        """The person's yes or no on carrying one untracked file into ticket checkouts. Never carried without a yes."""
        done = container.scout_desk().decide(str(form.get("app", "")), str(form.get("path", "")), str(form.get("decision", "")))
        said = "Saved. New and existing ticket checkouts get it on their next run." if done else "That file was not found in the scout's note."
        return RedirectResponse(f"/settings/apps?msg={quote(said)}#scout", status_code=303)

    @app.post("/settings/apps/files")
    def decide_worktree_file(request: Request, form: FormData = Depends(posted_form)):
        """The person's yes or no on carrying one untracked file (an env file, a registry login, a certificate) into ticket
        checkouts. Never carried without a yes; production files and private keys cannot be chosen at all."""
        done = container.decide_worktree_file(str(form.get("path", "")), str(form.get("decision", "")))
        said = "Saved. New and existing ticket checkouts get it on their next run." if done else (
            "That file cannot be carried: it is not an untracked file of the repo, or it is never carried.")
        return RedirectResponse(f"/settings/apps?msg={quote(said)}#files", status_code=303)

    @app.post("/settings/apps/scout/note")
    def edit_scout_note(request: Request, form: FormData = Depends(posted_form)):
        container.scout_desk().edit_note(str(form.get("app", "")), str(form.get("text", "")))
        return RedirectResponse("/settings/apps?msg=Saved.#scout", status_code=303)

    @app.post("/settings/apps/scout/settings")
    def scout_settings(request: Request, form: FormData = Depends(posted_form)):
        container.set_scout_settings(form.get("attempts", ""), str(form.get("model", "")).strip(), form.get("agent") == "yes",
                                     form.get("on_attach") == "yes", form.get("max_usd"))
        return RedirectResponse("/settings/apps?msg=Saved.#scout", status_code=303)

    @app.post("/settings/apps/switch")
    def switch_app(request: Request, form: FormData = Depends(posted_form)):
        """The reviewed way: start the new command, and save it only when the person pressed this and the app rendered."""
        given = entry(form)
        result = container.prove_app(given["command"], given["url"], given["route"], given["profile_ok"])
        if not result["ok"]:
            return render(request, AppsViewModel.load(container, {**given, "replacing": given["name"], "result": result}))
        container.upsert_app(given, replacing=given["name"])
        return RedirectResponse(f"/settings/apps?msg={quote('Switched. The next run starts it this way.')}", status_code=303)

    @app.post("/settings/apps/save")
    def save_app(request: Request, form: FormData = Depends(posted_form)):
        given = entry(form)
        try:
            container.upsert_app(given, replacing=str(form.get("replacing", "")))
        except ValueError as e:
            return render(request, AppsViewModel.load(container, message=str(e)))
        return RedirectResponse(f"/settings/apps?msg={quote('Saved. The next run uses this app.')}", status_code=303)

    @app.post("/settings/apps/remove")
    def remove_app(request: Request, form: FormData = Depends(posted_form)):
        container.remove_app(str(form.get("name", "")))
        return RedirectResponse(f"/settings/apps?msg={quote('Removed.')}", status_code=303)

    @app.post("/settings/apps/skip")
    def skip_apps():
        container.skip_apps_setup()
        return RedirectResponse(f"/settings?msg={quote('Saved. Pokepod will not ask you to set up apps again.')}#project",
                                status_code=303)
