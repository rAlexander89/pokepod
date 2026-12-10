"""Routes for Settings > Reinstall. The page shows what would go; a typed word does it; then setup starts over."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.datastructures import FormData

from pokepod.entrypoints.web.forms import posted_form
from pokepod.bootstrap import Container
from pokepod.entrypoints.web.rendering import render
from pokepod.entrypoints.web.viewmodels.reinstall import KEEPS, ReinstallCommands, ReinstallViewModel


def mount_reinstall(app: FastAPI, container: Container) -> None:
    @app.get("/settings/reinstall", response_class=HTMLResponse)
    def reinstall_page(request: Request, msg: str = ""):
        q = request.query_params
        keep = [k for k in KEEPS if q.get(f"keep_{k}") == "yes"]
        return render(request, ReinstallViewModel.load(container, keep, q.get("worktrees") == "yes", q.get("force") == "yes",
                                                       q.get("backup", "yes") != "no", msg[:400]))

    @app.post("/settings/reinstall")
    def reinstall_run(request: Request, form: FormData = Depends(posted_form)):
        keep = [k for k in KEEPS if form.get(f"keep_{k}") == "yes"]
        done, msg = ReinstallCommands.run(container, keep, form.get("worktrees") == "yes", form.get("force") == "yes",
                                          form.get("backup", "yes") != "no", str(form.get("confirm", "")))
        if done:
            return RedirectResponse("/setup?fresh=1", status_code=303)  # the first page after: browser-side notes are cleared too
        return RedirectResponse(f"/settings/reinstall?msg={quote(msg)}", status_code=303)
