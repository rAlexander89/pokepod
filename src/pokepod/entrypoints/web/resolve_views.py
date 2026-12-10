"""Routes for the resolution of a failure: run the proposed fix, check again, skip, or take the person's own suggestion.
Each is a plain form post that goes back to the page it came from, which shows the outcome."""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse

from pokepod.bootstrap import Container
from pokepod.entrypoints.web.viewmodels import resolution as vm

NOTE_KEYS = ("rid", "rmsg", "rout")


def _back(back: str, rid: str, message: str = "", output: str = "") -> RedirectResponse:
    parts = urlsplit(vm.safe_back(back))
    keep = [(k, v) for k, v in parse_qsl(parts.query) if k not in NOTE_KEYS]
    keep += [("rid", rid), ("rmsg", message[:300])] + ([("rout", output[-600:])] if output else [])
    return RedirectResponse(urlunsplit(("", "", parts.path, urlencode(keep), f"resolve-{rid}")), status_code=303)


def notes(request: Request) -> dict:
    """What the last press said, for the card it was about: {id, message, output}. Read from the query, never stored."""
    q = request.query_params
    return {"id": q.get("rid", ""), "message": q.get("rmsg", "")[:300], "output": q.get("rout", "")[:600]}


def mount_resolution(app: FastAPI, container: Container) -> None:
    from fastapi.responses import HTMLResponse
    from pokepod.entrypoints.web.rendering import render
    from pokepod.entrypoints.web.viewmodels.health import HealthViewModel

    @app.get("/settings/health", response_class=HTMLResponse)
    def health_page(request: Request):
        return render(request, HealthViewModel.load(container, notes(request)))

    async def read(request: Request):
        form = {k: str(v) for k, v in (await request.form()).items()}
        return vm.of(form), form

    def refresh(back: str) -> None:
        """A fix changes what a step's own check finds: run that check again so the step shows what is true now."""
        path = urlsplit(vm.safe_back(back)).path.strip("/").split("/")
        if len(path) == 2 and path[0] == "setup":
            try:
                container.setup_service().check(path[1])
            except Exception:
                pass

    @app.post("/resolve/run")
    async def resolve_run(request: Request):
        failure, form = await read(request)
        try:
            out = container.resolution().run(failure, confirmed=form.get("confirmed") == "yes")
        except Exception as e:
            return _back(form.get("back", ""), failure.id, str(e))
        if out.get("needs_confirm"):
            return _back(form.get("back", ""), failure.id, "This needs your separate yes: " + out["needs_confirm"])
        refresh(form.get("back", ""))
        return _back(form.get("back", ""), failure.id, out.get("message", ""), out.get("output", ""))

    @app.post("/resolve/check")
    async def resolve_check(request: Request):
        failure, form = await read(request)
        out = container.resolution().check_again(failure)
        refresh(form.get("back", ""))
        return _back(form.get("back", ""), failure.id, out.get("message", ""), out.get("output", ""))

    @app.post("/resolve/skip")
    async def resolve_skip(request: Request):
        failure, form = await read(request)
        container.resolution().skip(failure)
        return _back(form.get("back", ""), failure.id, "Left for now. It stays on the list until it is done.")

    @app.post("/resolve/suggest")
    async def resolve_suggest(request: Request):
        failure, form = await read(request)
        text = form.get("suggestion", "").strip()
        if not text:
            return _back(form.get("back", ""), failure.id, "Write what to try instead, then press Look again.")
        container.resolution().suggest(failure, text)
        return _back(form.get("back", ""), failure.id, "Looked again with what you said.")
