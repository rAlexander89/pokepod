"""Routes for the Paired runs pages. Every action is the person's own POST; none of them pushes or comments anywhere."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import FormData

from pokepod.entrypoints.web.forms import posted_form
from pokepod.bootstrap import Container
from pokepod.domain.execution.paired import PairedError
from pokepod.entrypoints.web.rendering import render
from pokepod.entrypoints.web.viewmodels.paired import PairedDetailViewModel, PairedListViewModel, as_json


def mount_paired(app: FastAPI, container: Container) -> None:
    def back(path: str, msg: str, anchor: str = "") -> RedirectResponse:
        return RedirectResponse(f"{path}?msg={quote(msg)}{anchor}", status_code=303)

    @app.get("/evals/paired", response_class=HTMLResponse)
    def paired_page(request: Request, msg: str = ""):
        return render(request, PairedListViewModel.load(container, msg[:300]))

    @app.get("/evals/paired.json")
    def paired_export():
        return Response(as_json(container), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="pokepod-paired-runs.json"'})

    @app.post("/evals/paired/settings")
    def paired_settings(request: Request, form: FormData = Depends(posted_form)):
        try:
            per_week = int(str(form.get("per_week") or 3))
        except ValueError:
            per_week = 3
        container.set_paired_runs(form.get("enabled") == "yes", per_week)
        return back("/evals/paired", "Saved.", "#settings")

    @app.post("/evals/paired/new")
    def paired_new(request: Request, posted: FormData = Depends(posted_form)):
        form = {k: str(v) for k, v in posted.items()}
        try:
            pair_id = container.create_paired(key=form.get("key", "").strip(), title=form.get("title", ""), brief=form.get("brief", ""),
                                              start=form.get("start", ""), test_cmd=form.get("test_cmd", ""),
                                              nature=form.get("nature", "other"))
        except (PairedError, RuntimeError, ValueError) as e:
            return back(form.get("back") or "/evals/paired", f"Not started: {e}")
        return back(f"/evals/paired/{pair_id}", "Started. Both paths are running; this page fills in when they finish.")

    @app.get("/evals/paired/{pair_id}", response_class=HTMLResponse)
    def paired_detail(request: Request, pair_id: int, msg: str = ""):
        vm = PairedDetailViewModel.load(container, pair_id, msg[:300])
        return HTMLResponse("No such paired run.", status_code=404) if vm is None else render(request, vm)

    @app.post("/evals/paired/{pair_id}/verdict")
    def paired_verdict(request: Request, pair_id: int, form: FormData = Depends(posted_form)):
        try:
            container.paired_verdict(pair_id, str(form.get("choice") or ""), str(form.get("reason") or ""),
                                     {"A": form.get("score_A"), "B": form.get("score_B")})
            msg = "Verdict saved. Both results are named below."
        except PairedError as e:
            msg = f"Not saved: {e}"
        return back(f"/evals/paired/{pair_id}", msg)

    @app.post("/evals/paired/{pair_id}/adopt")
    def paired_adopt(request: Request, pair_id: int, form: FormData = Depends(posted_form)):
        try:
            container.paired_adopt(pair_id, str(form.get("arm") or ""), str(form.get("key") or "").strip())
            msg = "Applied to the ticket's checkout. The other result is kept here."
        except (PairedError, RuntimeError) as e:
            msg = f"Not applied: {e}"
        return back(f"/evals/paired/{pair_id}", msg)
