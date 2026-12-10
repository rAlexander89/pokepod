"""Routes for Fix memory. Everything here stays on this machine; nothing is sent anywhere."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import FormData

from pokepod.entrypoints.web.forms import posted_form
from pokepod.bootstrap import Container
from pokepod.domain.workspace.config import ConfigError
from pokepod.entrypoints.web.rendering import render
from pokepod.entrypoints.web.viewmodels.memory import MemoryCommands, MemoryViewModel
from pokepod.entrypoints.web.viewmodels.report import local_path


def mount_memory(app: FastAPI, container: Container) -> None:
    def back(msg: str, record: int = 0) -> RedirectResponse:
        target = f"/settings/memory?msg={quote(msg)}" + (f"&open={record}" if record else "")
        return RedirectResponse(target, status_code=303)

    @app.get("/settings/memory", response_class=HTMLResponse)
    def memory_page(request: Request, q: str = "", verdict: str = "", open: int = 0, msg: str = ""):
        return render(request, MemoryViewModel.load(container, q, verdict, open, msg[:300]))

    @app.post("/settings/memory/save")
    def save_memory(request: Request, form: FormData = Depends(posted_form)):
        try:
            msg = container.set_memory(
                enabled=form.get("enabled") == "yes", embedder=str(form.get("embedder", "builtin")),
                remote_endpoint=str(form.get("remote_endpoint", "")), rescore_runs=str(form.get("rescore_runs", "2")),
                stale_days=str(form.get("stale_days", "90")), max_records=str(form.get("max_records", "5000")),
                redact=str(form.get("redact", "")), confirm_remote=form.get("confirm_remote") == "yes")
        except ConfigError as e:
            msg = f"Not saved: {e}"
        return back(msg)

    @app.post("/settings/memory/record/{record_id}/edit")
    def edit_record(record_id: int, summary: str = Form("")):
        return back(MemoryCommands.edit(container, record_id, summary), record_id)

    @app.post("/settings/memory/record/{record_id}/suggest")
    def suggest(record_id: int, on: str = Form("yes")):
        return back(MemoryCommands.do_not_suggest(container, record_id, on == "no"), record_id)

    @app.post("/settings/memory/record/{record_id}/delete")
    def delete_record(record_id: int):
        return back(MemoryCommands.delete(container, record_id))

    @app.post("/settings/memory/delete-all")
    def delete_all(confirm: str = Form("")):
        if confirm != "yes":
            return back("Nothing was deleted: tick the box to confirm.")
        return back(MemoryCommands.delete_all(container))

    @app.post("/settings/memory/reindex")
    def reindex():
        return back(MemoryCommands.reindex(container))

    @app.get("/settings/memory/export.json")
    def export():
        return Response(MemoryCommands.export(container), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="pokepod-fix-memory.json"'})

    @app.post("/settings/memory/apply")
    def apply(record: int = Form(0), confirm: str = Form(""), back_to: str = Form("", alias="back")):
        """Apply a past fix's setting, only after the person ticked the box on the card."""
        where = local_path(back_to)
        param = "notice" if where else "msg"
        where = where or "/settings/memory"
        said = "Nothing changed: tick the box to confirm." if confirm != "yes" else container.apply_fix(record)
        return RedirectResponse(f"{where}?{param}={quote(said)}", status_code=303)
