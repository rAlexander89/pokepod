"""Web app: links (internal repos and Jira boards), workflow runs, the board, and the agents pipeline.

Pages are server-rendered from view models. htmx swaps fragments for form posts; Alpine handles local UI
state. Config comes from POKEPOD_CONFIG and the SQLite file from POKEPOD_DB.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool

from pokepod.application.plugins.registry import RegistrationError
from pokepod.application.ports.tracker import IssueReader, TrackerError
from pokepod.bootstrap import Container, install_home as home, reinstall_disk
from pokepod.domain.tracker.changelog import issue_key_from_webhook
from pokepod.entrypoints.web import guard
from pokepod.entrypoints.web.forms import posted_body
from pokepod.entrypoints.web import slow
from pokepod.entrypoints.web import activity
from pokepod.entrypoints.web.rendering import go, redirect, render, set_spelling, spelled
from pokepod.entrypoints.web.viewmodels.links import CheckViewModel, LinksPanelViewModel, LinksViewModel
from pokepod.entrypoints.web.viewmodels.runs import RunsViewModel, RunStatusViewModel, RunViewModel, start_run
from pokepod.entrypoints.web.viewmodels.usage import SprintUsageViewModel, TicketUsageViewModel, UsageViewModel


def _mtime(path) -> int:
    import os
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def _cached(read, key, seconds: float = 30.0):
    """`read`, remembered until `key()` changes (the config file was saved) or a while passes: every page asks, and the
    answer changes when a person saves something."""
    import time
    held: list = [0.0, None, None]

    def get():
        now, k = time.monotonic(), key()
        if held[1] is None or k != held[2] or now - held[0] > seconds:
            held[0], held[1], held[2] = now, read(), k
        return held[1]
    return get


def create_app(
    config_path: Path | None = None,
    db_path: Path | None = None,
    jira: IssueReader | None = None,
    webhook_token: str | None = None,
    plugins=None,
    api_token: str | None = None,
) -> FastAPI:
    config_path = Path(config_path or Container.default_config_path())
    db_path = Path(db_path or home.db_path())
    container = Container(db_path, config_path, log=activity.Activity(), plugins=plugins)
    reinstall_disk.mark_serving(db_path)  # so `pokepod reinstall` knows a server is running here
    jr = jira or container.issue_reader()
    pipeline = container.trigger_pipeline(
        fetch_changelog=lambda key: jr.get_issue_changelog(key),
        search_keys=lambda: [],  # the poll is run by `pokepod poll`, not by the web app
    )
    token = webhook_token if webhook_token is not None else os.environ.get("POKEPOD_WEBHOOK_TOKEN", "")

    app = FastAPI(title="pokepod")
    guard.install(app)  # registered first, so the tunnel rule added later answers before it

    @app.get("/")
    def root():
        # an install with nothing in it starts with setup, not an empty board
        return redirect("/setup" if container.setup_service().snapshot()["new"] else "/runs")

    # --- links ---------------------------------------------------------------

    @app.get("/links", response_class=HTMLResponse)
    def links_page(request: Request):
        return render(request, LinksViewModel.load(container))

    @app.post("/links/repo", response_class=HTMLResponse)
    def add_repo(request: Request, name: str = Form(...), repo_path: str = Form(...)):
        return render(request, LinksPanelViewModel.add_repo(container, name, repo_path))

    @app.post("/links/repo/labels", response_class=HTMLResponse)
    def repo_labels(request: Request, labels: str = Form("")):
        return render(request, LinksPanelViewModel.set_labels(container, labels))

    @app.post("/links/repo/run-commands", response_class=HTMLResponse)
    def repo_run_commands(request: Request, name: str = Form(...), test_cmd: str = Form(""), install_cmd: str = Form(""),
                          build_cmd: str = Form("")):
        return render(request, LinksPanelViewModel.set_commands(container, name, test_cmd, install_cmd, build_cmd))

    @app.post("/links/repo/commits", response_class=HTMLResponse)
    def repo_commits(request: Request, name: str = Form(...), style: str = Form(...)):
        return render(request, LinksPanelViewModel.set_commit_style(container, name, style))

    @app.post("/links/repo/remove", response_class=HTMLResponse)
    def remove_repo(request: Request, name: str = Form(...)):
        return render(request, LinksPanelViewModel.remove_repo(container, name))

    @app.post("/links/board", response_class=HTMLResponse)
    def add_board(request: Request, provider: str = Form(...), ref: str = Form(...), label: str = Form("")):
        return render(request, LinksPanelViewModel.add_board(container, provider, ref, label))

    @app.post("/links/board/remove", response_class=HTMLResponse)
    def remove_board(request: Request, provider: str = Form(...), ref: str = Form(...)):
        return render(request, LinksPanelViewModel.remove_board(container, provider, ref))

    @app.post("/links/check", response_class=HTMLResponse)
    def check_links(request: Request):
        return render(request, CheckViewModel.run(container, jr))

    # --- jira webhook --------------------------------------------------------

    @app.post("/webhooks/jira")
    def jira_webhook(token_param: str = "", body: bytes = Depends(posted_body)):
        # Fails closed: with no token configured, every request is refused.
        if not token or token_param != token:
            raise HTTPException(403, "bad token")
        payload = json.loads(body)
        key = issue_key_from_webhook(payload)
        if key is None:
            pipeline.changes.mark_webhook()
            return {"routed": 0}
        try:
            decisions = pipeline.on_webhook(key)
        except TrackerError as e:
            raise HTTPException(502, str(e))
        return {"routed": len(decisions), "actions": [d.action for d in decisions]}

    # --- runs ----------------------------------------------------------------

    @app.post("/notices/{notice_id}/retry")
    def retry_notice(notice_id: int, request: Request):
        notices = container.notices()
        notice = next((n for n in notices.open_notices() if n["id"] == notice_id), None)
        retry = container.retry_actions().get(notice["action"]) if notice and notice["action"] else None
        if notice is not None and retry is not None:
            try:
                retry()
            except Exception as e:  # the failure becomes the open notice; the old one is resolved below
                notices.resolve_action(notice["action"])
                notices.raise_notice("error", notice["source"], str(e), action=notice["action"])
            else:
                notices.resolve_action(notice["action"])
                notices.raise_notice("success", notice["source"], f"{notice['source']}: try again succeeded",
                                     action=notice["action"])
        return redirect(request.headers.get("referer") or "/runs")

    @app.get("/notices/{notice_id}/open")
    def open_notice(notice_id: int):
        from pokepod.entrypoints.web.notice_links import READ_ON_OPEN, destination
        notices = container.notices()
        notice = next((n for n in notices.open_notices() if n["id"] == notice_id), None)
        if notice is None:
            return redirect("/notifications")
        if notice["kind"] in READ_ON_OPEN:
            notices.acknowledge(notice_id)
        else:
            notices.mark_seen(notice_id)
        return redirect(destination(notice)[0] or "/notifications")

    @app.post("/notices/{notice_id}/dismiss")
    def dismiss_notice(notice_id: int, request: Request):
        container.notices().acknowledge(notice_id)
        return redirect(request.headers.get("referer") or "/runs")

    @app.post("/notices/dismiss-all")
    def dismiss_all_notices(request: Request):
        container.notices().acknowledge_all()
        return redirect(request.headers.get("referer") or "/notifications")

    @app.get("/notifications", response_class=HTMLResponse)
    def notifications_page(request: Request):
        from pokepod.entrypoints.web.viewmodels.notifications import NotificationsViewModel
        return render(request, NotificationsViewModel.load(container))

    @app.get("/usage", response_class=HTMLResponse)
    def usage_page(request: Request):
        return render(request, UsageViewModel.load(container))

    @app.get("/usage/sprint/{sprint}", response_class=HTMLResponse)
    def sprint_usage_page(request: Request, sprint: str):
        vm = SprintUsageViewModel.load(container, sprint)
        if vm is None:
            raise HTTPException(404, "no runs in this sprint")
        return render(request, vm)

    @app.get("/usage/{key}", response_class=HTMLResponse)
    def ticket_usage_page(request: Request, key: str):
        vm = TicketUsageViewModel.load(container, key)
        if vm is None:
            raise HTTPException(404, "no runs for this ticket")
        return render(request, vm)

    @app.get("/runs", response_class=HTMLResponse)
    def runs_page(request: Request):
        return render(request, RunsViewModel.load(container))

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: str):
        vm = RunStatusViewModel.load(container, run_id)
        if vm is None:
            raise HTTPException(404, "no such run")
        return render(request, RunViewModel(run=vm.run, snap=vm.snap))

    @app.post("/runs")
    def start(request: Request, brief: str = Form(..., alias="request")):
        brief = brief.strip()
        if not brief:
            raise HTTPException(422, "request is empty")
        return go(request, f"/runs/{start_run(container, brief)}")

    @app.post("/runs/{run_id}/decision", response_class=HTMLResponse)
    def decide(request: Request, run_id: str, approved: str = Form(...)):
        vm = RunStatusViewModel.decide(container, run_id, approved == "yes")
        if vm is None:
            raise HTTPException(404, "no such run")
        return render(request, vm)

    from pokepod.entrypoints.web.board_views import mount_board

    set_spelling(container.shown)  # every page shows its commands the way they run from any shell (issue 130)
    app.state.notices = container.notices()  # every page shows the open count from this port
    app.state.freshness = container.freshness
    app.state.telemetry_unanswered = container.telemetry_unanswered  # every page asks until it is answered
    app.state.apps_to_set_up = container.apps_to_set_up  # and says so, once, when a repo's apps are not set up
    app.state.setup_summary = _cached(lambda: container.setup_service().snapshot(), lambda: _mtime(container.config_path))  # "Setup: N of 10", and the one notice
    app.state.apps_unset = container.apps_unset  # and while they are not, on the Settings and Links checklists
    try:  # an install that already works has saved no apps: say so once in Needs you
        container.announce_apps_setup()
        container.announce_app_review()
        container.announce_claude_access()
    except Exception:
        pass  # a notice that cannot be raised changes nothing
    try:  # the scout looks once at each saved app that has no note, and says when the repo's run instructions changed
        container.scout_notice_pass()
    except Exception:
        pass
    mount_board(app, container)
    from pokepod.entrypoints.web.settings_views import mount_settings
    mount_settings(app, container)
    from pokepod.entrypoints.web.evals_views import mount_evals
    mount_evals(app, container)
    from pokepod.entrypoints.web.paired_views import mount_paired
    mount_paired(app, container)
    from pokepod.entrypoints.web.report_views import mount_report
    mount_report(app, container)
    from pokepod.entrypoints.web.setup_views import mount_setup
    mount_setup(app, container)
    from pokepod.entrypoints.web.resolve_views import mount_resolution
    mount_resolution(app, container)
    from pokepod.entrypoints.web.rendering import templates as _templates
    from pokepod.entrypoints.web.viewmodels import resolution as _resolution
    _templates.env.globals["resolution_card"] = lambda failure, back: _resolution.cards(container, [_resolution.of(failure)], back)[0]
    from pokepod.entrypoints.web.apps_views import mount_apps
    mount_apps(app, container)
    from pokepod.entrypoints.web.memory_views import mount_memory
    mount_memory(app, container)
    from pokepod.entrypoints.web.reinstall_views import mount_reinstall
    mount_reinstall(app, container)
    from pokepod.entrypoints.web.updates_views import mount_updates
    mount_updates(app, container)
    from pokepod.entrypoints.web.agents_views import mount_agents

    mount_agents(app, container)
    from pokepod.entrypoints.web.api import mount_api

    mount_api(app, container, api_token if api_token is not None else os.environ.get("POKEPOD_API_TOKEN") or None)
    wear_the_shell(app)
    watch_slow_actions(app)
    mount_plugin_routes(app, container.plugins.registry.routes)  # last: the core's paths are taken first
    mount_plugin_screens(app, container.plugins.registry.screens)
    return app


def wear_the_shell(app: FastAPI) -> None:
    """A plugin page is its own HTML document. The core puts its <main> into the app shell, so every screen looks alike.

    Only an HTML page that does not already carry the shell is changed; the core's own pages are left as they are.
    """
    import re
    from starlette.responses import Response
    from pokepod.entrypoints.web.rendering import templates

    @app.middleware("http")
    async def shell(request: Request, call_next):
        response = await call_next(request)
        if request.method != "GET" or not response.headers.get("content-type", "").startswith("text/html"):
            return response
        body = b"".join([chunk async for chunk in response.body_iterator]).decode()
        main = re.search(r"<main[^>]*>(.*)</main>", body, re.S)
        if 'class="app' in body or main is None:
            return Response(body, status_code=response.status_code, headers={k: v for k, v in response.headers.items()
                                                                              if k.lower() != "content-length"},
                            media_type="text/html")
        title = re.search(r"<title>(.*?)</title>", body, re.S)
        return await run_in_threadpool(lambda: spelled(templates.TemplateResponse(request, "plugin_page.html", {
            "page_title": title.group(1) if title else "", "page_body": main.group(1)}, status_code=response.status_code)))


def watch_slow_actions(app: FastAPI) -> None:
    """Note each slow action while it runs (slow.py), for a page that is opened again or has stopped waiting for it."""
    app.state.running = running = slow.Running()

    @app.middleware("http")
    async def note(request: Request, call_next):
        action = slow.match(request.url.path) if request.method == "POST" else None
        if action is None:
            return await call_next(request)
        token = running.start(slow.home_of(request.headers.get("referer") or request.url.path), action)
        try:
            return await call_next(request)
        finally:
            running.end(token)

    @app.get("/busy")
    def busy(page: str = ""):
        return {"running": running.on(slow.home_of(page))}


def mount_plugin_screens(app: FastAPI, screens) -> None:
    """Each plugin screen is a page at its path, with a navigation tab. The core's own paths are taken first."""
    from fastapi.responses import HTMLResponse
    from pokepod.entrypoints.web.rendering import templates
    served = {getattr(r, "path", None) for r in app.routes}
    tabs = []
    for screen in screens:
        if screen.path in served:
            raise RegistrationError(f"{screen.plugin} cannot serve {screen.path}: the core already serves it")

        def page(request: Request, _handler=screen.handler):
            return HTMLResponse(_handler(request))

        app.add_api_route(screen.path, page, methods=["GET"], response_class=HTMLResponse)
        served.add(screen.path)
        tabs.append((screen.tab, screen.path))
    templates.env.globals["plugin_tabs"] = tabs
    app.state.tab_badges = {s.path: s.badge for s in screens if s.badge}


def mount_plugin_routes(app: FastAPI, routes) -> None:
    """Serve the paths the plugins registered. A path the core already serves is an error, not an overwrite."""
    served = {(getattr(r, "path", None), m) for r in app.routes for m in (getattr(r, "methods", None) or ())}
    for route in routes:
        taken = [m for m in route.methods if (route.path, m) in served]
        if taken:
            raise RegistrationError(f"{route.plugin} cannot serve {route.path} {taken}: the core already serves it")
        app.add_api_route(route.path, route.handler, methods=list(route.methods))
        served.update((route.path, m) for m in route.methods)
