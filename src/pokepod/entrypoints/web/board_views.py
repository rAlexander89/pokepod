"""Routes for the board pages. Each one creates a view model and renders it; the logic is in the view models."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse

from pokepod.domain.workspace.config import ConfigError
from pokepod.bootstrap import Container
from pokepod.entrypoints.web.rendering import redirect, render, templates
from pokepod.entrypoints.web.viewmodels.board import (
    BacklogViewModel, BoardViewModel, ItemViewModel, OutboxViewModel, SprintsViewModel, SprintViewModel,
)
from pokepod.entrypoints.web.viewmodels.browser import browser_bundle, browser_file
from pokepod.entrypoints.web.viewmodels.run_output import RunEventsViewModel, RunOutputViewModel, raw_lines
from pokepod.entrypoints.web.viewmodels.pipeline import PipelineCommands
from pokepod.entrypoints.web.viewmodels import rerun
from pokepod.entrypoints.web.viewmodels.ticket import TicketViewModel


def mount_board(app: FastAPI, container: Container) -> None:
    @app.api_route("/board/ticket/{rest:path}", methods=["GET", "POST"], include_in_schema=False)
    def moved_ticket(rest: str, request: Request):
        query = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(f"/sprints/ticket/{quote(rest)}{query}", status_code=307)

    @app.get("/board", response_class=HTMLResponse)
    def board_page(request: Request):
        return render(request, BoardViewModel.load(container))

    @app.get("/board/backlog", response_class=HTMLResponse)
    def backlog_page(request: Request, sent: int = 0):
        return render(request, BacklogViewModel.load(container, sent=bool(sent)))

    @app.get("/board/sprints", response_class=HTMLResponse)
    def sprints_page(request: Request):
        return render(request, SprintsViewModel.load(container))

    @app.get("/board/sprints/{sprint_id}", response_class=HTMLResponse)
    def sprint_page(request: Request, sprint_id: str):
        vm = SprintViewModel.load(container, sprint_id)
        return HTMLResponse("No such sprint.", status_code=404) if vm is None else render(request, vm)

    @app.get("/board/item/{key}", response_class=HTMLResponse)
    def item_page(request: Request, key: str):
        vm = ItemViewModel.load(container, key)
        return HTMLResponse("No such ticket.", status_code=404) if vm is None else render(request, vm)

    @app.get("/sprints/ticket/{key}", response_class=HTMLResponse)
    def ticket_page(request: Request, key: str, notice: str = "", history: str = "", run: str = ""):
        vm = TicketViewModel.load(container, key, notice, history if history in ("pokepod", "jira", "github") else "", run)
        if vm is None:
            page = templates.get_template("gone.html").render(request=request, what=f"Ticket {key[:40]}")
            return HTMLResponse(page, status_code=404)
        return render(request, vm)

    @app.get("/sprints/ticket/{key}/output", response_class=HTMLResponse)
    def output_panel(request: Request, key: str, run: str = ""):
        return render(request, RunOutputViewModel.load(container, key, run))

    @app.get("/sprints/ticket/{key}/output/{run_id}")
    def output_events(key: str, run_id: str, after: int | None = None, before: int | None = None):
        chunk = RunEventsViewModel.chunk(container, key, run_id, after, before)
        return PlainTextResponse("No such run.", status_code=404) if chunk is None else JSONResponse(chunk)

    @app.get("/sprints/ticket/{key}/output/{run_id}/raw/{name}")
    def output_raw(key: str, run_id: str, name: str, tail: bool = False):
        lines = raw_lines(container, key, run_id, name, tail)
        if lines is None:
            return PlainTextResponse("No such file.", status_code=404)
        return StreamingResponse(lines, media_type="text/plain; charset=utf-8",
                                 headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    # A browser check's screenshots may show the app's data: they are served from this machine only, never uploaded.
    safe = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}

    @app.get("/sprints/ticket/{key}/browser/{run_id}/file/{name}")
    def browser_check_file(key: str, run_id: str, name: str):
        found = browser_file(container, key, run_id, name)
        if found is None:
            return PlainTextResponse("No such file.", status_code=404)
        return FileResponse(found[0], media_type=found[1], headers=safe)

    @app.get("/sprints/ticket/{key}/browser/{run_id}/bundle.zip")
    def browser_check_bundle(key: str, run_id: str):
        data = browser_bundle(container, key, run_id)
        if data is None:
            return PlainTextResponse("No such check.", status_code=404)
        return Response(data, media_type="application/zip", headers={
            **safe, "Content-Disposition": f'attachment; filename="browser-check-{key}-{run_id}.zip"'})

    @app.post("/sprints/ticket/{key}/repo")
    def ticket_repo(key: str, repo: str = Form("")):
        try:
            now = container.choose_ticket_repo(key, repo.strip())
            said = f"{key} is worked in {now}."
        except ConfigError as e:
            said = str(e)
        return redirect(f"/sprints/ticket/{key}?notice={quote(said)}")

    @app.post("/sprints/ticket/{key}/send-back")
    def send_back(key: str, to: str = Form(""), reason: str = Form("")):
        return redirect(f"/sprints/ticket/{key}?notice={quote(TicketViewModel.send_back(container, key, to, reason))}")

    @app.post("/sprints/ticket/{key}/plan/approve")
    def approve_plan(key: str, note: str = Form(""), confirm: str = Form(""), dev_model: str = Form("")):
        notice = TicketViewModel.approve_plan(container, key, note, confirm, dev_model)
        return redirect(f"/sprints/ticket/{key}?notice={quote(notice)}")

    @app.post("/sprints/ticket/{key}/plan/changes")
    def plan_changes(key: str, text: str = Form("")):
        return redirect(f"/sprints/ticket/{key}?notice={quote(TicketViewModel.request_plan_changes(container, key, text))}")

    @app.post("/sprints/ticket/{key}/pokerun/approve")
    def approve_pokerun(key: str, seen: str = Form(""), confirm: str = Form("")):
        return redirect(f"/sprints/ticket/{key}?notice={quote(TicketViewModel.approve_pokerun(container, key, seen, confirm))}")

    @app.post("/sprints/ticket/{key}/pokerun/edit")
    def edit_pokerun(key: str, commands: str = Form(""), timeout: str = Form(""), layer: list[str] = Form([]),
                     offered: list[str] = Form([]), browser: str = Form(""), has_browser: str = Form("")):
        left_out = [k for k in offered if k not in layer]
        notice = TicketViewModel.edit_pokerun(container, key, commands, left_out, timeout,
                                              browser if has_browser else None)
        return redirect(f"/sprints/ticket/{key}?notice={quote(notice[:600])}#pokerun")

    @app.post("/sprints/ticket/{key}/pokerun/send-back")
    def send_back_pokerun(key: str, reason: str = Form("")):
        return redirect(f"/sprints/ticket/{key}?notice={quote(TicketViewModel.send_back_pokerun(container, key, reason))}")

    @app.post("/sprints/ticket/{key}/answer")
    def answer_flag(key: str, answer: str = Form(""), seen: str = Form("")):
        return redirect(f"/sprints/ticket/{key}?notice={quote(TicketViewModel.answer(container, key, answer, seen))}")

    @app.post("/sprints/ticket/{key}/app")
    def set_app_command(key: str, command: str = Form(""), skip: str = Form("")):
        notice = TicketViewModel.set_app(container, key, command, skip == "yes")
        return redirect(f"/sprints/ticket/{key}?notice={quote(notice)}")

    @app.post("/sprints/ticket/{key}/flag/done")
    def confirm_merged(key: str):
        return redirect(f"/sprints/ticket/{key}?notice={quote(TicketViewModel.confirm_merged(container, key))}")

    @app.post("/sprints/ticket/{key}/rerun/qa")
    def rerun_qa(key: str, instruction: str = Form(""), commands: str = Form(""), confirm: str = Form("")):
        notice = rerun.start(container, key, instruction, commands) if confirm == "yes" else "Not started: confirm it first."
        return redirect(PipelineCommands(container).ticket_url(key, notice))

    @app.post("/sprints/ticket/{key}/perf-review")
    def set_perf_review(key: str, needed: str = Form("yes")):
        notice = TicketViewModel.set_performance_review(container, key, needed == "yes")
        return redirect(PipelineCommands(container).ticket_url(key, notice))

    @app.post("/sprints/ticket/{key}/intake/both")
    def plan_with_both(key: str):
        return redirect(PipelineCommands(container).ticket_url(key, TicketViewModel.plan_with_both(container, key)))

    @app.post("/sprints/ticket/{key}/flag/rerun-pokerun")
    def rerun_pokerun(key: str):
        commands = PipelineCommands(container)
        TicketViewModel.clear_flags(container, key)
        return redirect(commands.ticket_url(key, commands.pokerun(key)))

    @app.post("/sprints/ticket/{key}/flag/clear")
    def clear_flag(key: str, flag: str = Form("")):
        if flag:
            TicketViewModel.clear_flag(container, key, flag)
        else:
            TicketViewModel.clear_flags(container, key)
        return redirect(f"/sprints/ticket/{key}")

    @app.get("/board/outbox", response_class=HTMLResponse)
    def outbox_page(request: Request):
        return render(request, OutboxViewModel.load(container))

    @app.post("/board/outbox/{item_id}/retry")
    def retry_item(item_id: int):
        OutboxViewModel.retry(container, item_id)
        return redirect("/board/outbox")
