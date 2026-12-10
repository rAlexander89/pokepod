"""Routes for Report a problem. Nothing is sent from here: the page builds the issue text and a link to GitHub."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from pokepod.bootstrap import Container
from pokepod.entrypoints.web.rendering import render
from pokepod.entrypoints.web.viewmodels.report import ReportViewModel


def mount_report(app: FastAPI, container: Container) -> None:
    @app.get("/report", response_class=HTMLResponse)
    def report_page(request: Request, what: str = "", expected: str = "", detail: str = "", back: str = ""):
        return render(request, ReportViewModel.load(container, what, expected, detail, back))
