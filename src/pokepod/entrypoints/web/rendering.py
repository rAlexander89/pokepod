"""Rendering: a view model and its template make a response."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from pokepod.entrypoints.web import slow
from pokepod.entrypoints.web.notice_links import with_link
from pokepod.entrypoints.web.pipeline import agent_name, role_name, role_words, stage_name
from pokepod.entrypoints.web.text import headline, key_parts, markdown_blocks, preview, strip_ansi
from pokepod.entrypoints.web.viewmodels.base import ViewModel

HERE = Path(__file__).parent


def badge_counts(app) -> dict[str, int]:
    """The number each plugin tab shows, by path. A plugin that cannot count shows none; the page still loads."""
    counts = {}
    for path, count in getattr(app.state, "tab_badges", {}).items():
        try:
            counts[path] = int(count())
        except Exception:
            counts[path] = 0
    return counts


def alerts_signature(open_now: list[dict]) -> str:
    """Changes when an alert is raised, read or resolved, so an open page knows to redraw its alerts."""
    return ",".join(str(n["id"]) for n in open_now if not n.get("seen_at"))


def _shared_context(request: Request) -> dict:
    """What every page shows: the open notices, from the notice port the app was built with, for the toast."""
    notices = getattr(request.app.state, "notices", None)
    open_now = notices.open_notices() if notices is not None else []
    unanswered = getattr(request.app.state, "telemetry_unanswered", None)
    freshness = getattr(request.app.state, "freshness", None)
    apps_unset = getattr(request.app.state, "apps_to_set_up", None)
    summary = getattr(request.app.state, "setup_summary", None)
    setup = summary() if summary else None
    unset_now = getattr(request.app.state, "apps_unset", None)
    running = getattr(request.app.state, "running", None)
    home = slow.home_of(request.url.path)
    return {"slow_actions": slow.for_the_page(), "page_home": home,
            "running_here": running.on(home) if running is not None and request.method == "GET" else [],
            "setup_notice": setup["notice_text"] if setup and setup["notice"] else "",
            "setup_progress": f"Setup: {setup['done']} of {setup['total']} done" if setup and not setup["new"] and setup["left"] else "",
            "ask_apps": bool(apps_unset and apps_unset()), "apps_unset_list": (unset_now() if unset_now else []), "alerts_sig": alerts_signature(open_now), "freshness": freshness, "open_notice_count": len(open_now), "toast_notices": [with_link(n) for n in open_now if not n.get("seen_at")], "tab_badges": badge_counts(request.app),
            "ask_telemetry": bool(unanswered and unanswered())}


def ticks(text) -> Markup:
    """`word` in a message shows as code. Everything else is escaped."""
    return Markup(re.sub(r"`([^`\n]+)`", r"<code>\1</code>", str(escape(text or ""))))


templates = Jinja2Templates(directory=str(HERE / "templates"), context_processors=[_shared_context])
templates.env.filters["ticks"] = ticks
templates.env.filters["key_parts"] = key_parts
templates.env.filters["preview"] = preview
templates.env.filters["headline"] = headline
templates.env.filters["markdown_blocks"] = markdown_blocks
# no page shows terminal codes, wherever the text came from; markup the templates made themselves is left alone
templates.env.finalize = lambda value: strip_ansi(value) if type(value) is str and "\x1b" in value else value
for _filter in (agent_name, role_name, role_words, stage_name):
    templates.env.filters[_filter.__name__] = _filter


# Every command a page shows is spelled so it runs from any shell: the app sets this to the Container's `shown` (issue 130).
# Both ways a page is made pass through it, so no template or message can show a bare `pokepod ...` by being forgotten.
_spell = lambda text: text  # noqa: E731


def set_spelling(spell) -> None:
    global _spell
    _spell = spell


def spelled(response: HTMLResponse) -> HTMLResponse:
    """A rendered page with its commands spelled out."""
    body = _spell(response.body.decode("utf-8", "replace")).encode("utf-8")
    response.body = body
    response.headers["content-length"] = str(len(body))
    return response


def render(request: Request, vm: ViewModel, status_code: int = 200) -> HTMLResponse:
    """The view model bound to its template."""
    return spelled(templates.TemplateResponse(request, vm.template, vm.bindings(), status_code=status_code))


def render_to_string(vm: ViewModel, template: str = "") -> str:
    """The same, as text: for the live stream, which sends fragments. `template` picks another fragment of the model."""
    return _spell(templates.get_template(template or vm.template).render(**vm.bindings()))


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def go(request: Request, url: str) -> Response:
    """htmx follows HX-Redirect itself; a plain form post gets a normal redirect."""
    if request.headers.get("HX-Request") == "true":
        return Response(status_code=200, headers={"HX-Redirect": url})
    return redirect(url)
