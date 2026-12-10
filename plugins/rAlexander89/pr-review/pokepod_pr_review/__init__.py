"""Reviews of your organization's pull requests, as a pokepod plugin. It imports only pokepod.plugin_api and FastAPI.

While you turn it on, and between the hours you set, it looks every few minutes at the open pull requests of your linked
GitHub repos. For each one that wants your review it drafts one, with a model that has no tools. You read the draft on
the diff, edit it, choose the verdict and post it. It never posts by itself.
"""

from __future__ import annotations

from datetime import datetime
from urllib.parse import quote

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from pokepod import plugin_api as api

from . import pages
from .github import GitHub
from .service import Reviewer
from .store import STEPS, Store

IDENTITY = "rAlexander89/pr-review"


async def _posted(request: Request):
    """The form, read first, so the handler can be a plain `def` and run off the server's event loop."""
    return await request.form()


def _number(values, name: str, label: str, low: int, high: int) -> str:
    try:
        number = int(values.get(name, "").strip())
    except ValueError:
        raise api.ContractError(f"{label} must be a whole number") from None
    if not low <= number <= high:
        raise api.ContractError(f"{label} must be from {low} to {high}")
    return str(number)


class Plugin:
    manifest = api.Manifest(name=IDENTITY, version="0.1.0", api=">=0.1,<0.2",
                            source="https://github.com/rAlexander89/pokepod", settings_version=1)

    def __init__(self, github=None):
        self._github = github or GitHub()
        self.reviewer: Reviewer | None = None

    def register(self, host: api.Host) -> None:
        store = Store(host.store)
        reviewer = self.reviewer = Reviewer(host=host, store=store, github=self._github)

        def box_status() -> str:  # inside Settings: the plain state, with no "go to Settings"
            s = store.settings()
            state = (f"On: checks every {s['minutes']} minutes from {s['start_hour']}:00 to {s['end_hour']}:00."
                     if s["watch"] else "Off.")
            return f"{state} {reviewer.watching()}"

        def status() -> str:
            s = store.settings()
            if not s["watch"]:
                return f"Off: Pokepod is not looking for pull requests. {reviewer.watching()}"
            checked = (datetime.fromtimestamp(reviewer.last_check).strftime("%H:%M") if reviewer.last_check else "not yet")
            running = " Reviewing now." if reviewer.busy() else ""
            paused = " Work is paused." if host.paused() else ""
            return (f"Checks every {s['minutes']} minutes from {s['start_hour']}:00 to {s['end_hour']}:00 while the app "
                    f"is running. Last check: {checked}.{running}{paused} {reviewer.watching()}")

        def save(values) -> str:
            start = _number(values, "start_hour", "Start hour", 0, 23)
            end = _number(values, "end_hour", "End hour", 1, 24)
            if int(start) >= int(end):
                raise api.ContractError("the start hour must be before the end hour")
            model = values.get("model", "").strip()
            if not model:
                raise api.ContractError("name a model")
            store.save_settings({"watch": "on" if values.get("watch") else "", "start_hour": start, "end_hour": end,
                                 "minutes": _number(values, "minutes", "Minutes between checks", 1, 120), "model": model})
            return "Saved."

        def back(path: str, message: str = "") -> RedirectResponse:
            return RedirectResponse(f"{path}?msg={quote(message)}" if message else path, status_code=303)

        def list_screen(request: Request) -> str:
            s = store.settings()
            return pages.list_page(store.newest(), status=status(), problem=reviewer.problem,
                                   message=request.query_params.get("msg", ""), off=not s["watch"],
                                   tell_cost=bool(s["watch"]) and not s.get("cost_seen"))

        def draft_screen(draft_id: int, msg: str = "") -> HTMLResponse:
            draft = store.get(draft_id)
            if draft is None:
                return HTMLResponse(pages.gone(), status_code=404)
            return HTMLResponse(pages.draft_page(draft, msg))

        def draft_for(repo: str = "", number: int = 0):  # where an alert from before alerts had links leads
            draft = store.latest(repo, number)
            return back(f"/pr-reviews/{draft['id']}") if draft else HTMLResponse(pages.gone(), status_code=404)

        def check_now():
            if host.paused():
                return back("/pr-reviews", "Work is paused.")
            once = "" if store.settings()["watch"] else "Reviews are off, so this checks once. "
            started = reviewer.start(by_hand=True)
            return back("/pr-reviews", f"{once}Checking. Reload in a minute." if started else "A check is already running.")

        def cost_seen():
            store.save_settings({"cost_seen": "yes"})
            return back("/pr-reviews")

        def decide(draft_id: int, form=Depends(_posted)):
            draft = store.get(draft_id)
            if draft is None:
                return HTMLResponse("no such review", status_code=404)
            if form.get("action") == "discard":
                reviewer.discard(draft_id)
                return back("/pr-reviews", "Discarded. Nothing was posted.")
            if form.get("action") != "post":
                return back(f"/pr-reviews/{draft_id}")
            kept = [{**f, "body": str(form.get(f"body_{i}", "")).strip(), "blocking": form.get(f"level_{i}") == "blocking"}
                    for i, f in enumerate(draft["findings"]) if form.get(f"keep_{i}")]
            try:
                reviewer.publish(draft_id, verdict=str(form.get("verdict", "")), summary=str(form.get("summary", "")),
                                 findings=[f for f in kept if f["body"]])
            except ValueError as e:
                return back(f"/pr-reviews/{draft_id}", str(e))
            return back("/pr-reviews", "Posted to GitHub.")

        host.migrations(IDENTITY, STEPS)
        host.screen("/pr-reviews", list_screen, tab="Reviews", badge=lambda: len(store.with_status("pending")))
        host.route("/pr-reviews/check", check_now, methods=("POST",))
        host.route("/pr-reviews/cost-seen", cost_seen, methods=("POST",))
        host.route("/pr-reviews/for", draft_for, methods=("GET",))
        host.route("/pr-reviews/{draft_id}", draft_screen, methods=("GET",))
        host.route("/pr-reviews/{draft_id}", decide, methods=("POST",))
        host.settings_box(
            "watch", "Pull request reviews",
            [api.SettingField("watch", "Watch for pull requests to review", "checkbox",
                              help="Drafting a review spends your tokens and sends the pull request's diff to Claude."),
             api.SettingField("start_hour", "From (hour, 0 to 23)", "number"),
             api.SettingField("end_hour", "To (hour, 1 to 24)", "number"),
             api.SettingField("minutes", "Minutes between checks", "number"),
             api.SettingField("model", "Model", "text")],
            save=save, values=store.settings, status=box_status,
            help="Drafts wait on the Reviews tab. Nothing is posted until you post it.")
        def poll() -> str:
            reviewer.tick()
            if not store.settings()["watch"]:
                return "off"
            return reviewer.problem or ("checking" if reviewer.busy() else f"{len(store.with_status('pending'))} waiting for you")

        host.poller("watch", "Pull requests to review", poll,
                    minutes=lambda: int(store.settings()["minutes"]),
                    set_minutes=lambda minutes: store.save_settings({"minutes": str(max(1, min(120, minutes)))}),
                    enabled=lambda: bool(store.settings()["watch"]),
                    set_enabled=lambda on: store.save_settings({"watch": "on" if on else ""}))


__all__ = ["Plugin"]
