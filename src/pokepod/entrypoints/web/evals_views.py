"""Routes for the Evals page. A share is made only by the person's own POST, and only what the page showed is sent."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from pokepod.bootstrap import Container
from pokepod.domain.execution.evals import EvalError
from pokepod.entrypoints.web.rendering import render
from pokepod.entrypoints.web.viewmodels.evals import EvalsViewModel


def mount_evals(app: FastAPI, container: Container) -> None:
    @app.get("/evals", response_class=HTMLResponse)
    def evals_page(request: Request, msg: str = ""):
        return render(request, EvalsViewModel.load(container, msg[:300]))

    @app.post("/evals/share")
    async def share_evals(request: Request):
        if (await request.form()).get("confirm") != "yes":
            return RedirectResponse(f"/evals?msg={quote('Nothing was shared: tick the box to confirm.')}#share", status_code=303)
        try:
            sent = container.share_evals()
            msg = f"Shared {sent} run(s). They are listed on pokepod.ai/data." if sent else "Nothing new to share."
        except EvalError as e:
            msg = f"Not shared: {e}"
        return RedirectResponse(f"/evals?msg={quote(msg)}#share", status_code=303)
