"""The pollers as Settings and Activity show them."""

from __future__ import annotations

from pokepod.entrypoints.web.viewmodels.board import when


def polling_rows(container) -> list[dict]:
    now = container.clock()
    rows = []
    for r in container.scheduler().rows():
        due = max(0, int((r["next_run"] - now) // 60))
        rows.append({**r, "last": when(int(r["last_run"]), "%H:%M") if r["last_run"] else "not yet",
                     "next": "—" if not r["on"] or r["why_not"] else "running now" if r["running"] else
                     "now" if not due else f"in {due} min"})
    return rows


def change(container, name: str, *, minutes: str = "", on: bool = False, run: bool = False) -> str:
    """Change one poller, or run it now. Returns what to tell the person."""
    scheduler = container.scheduler()
    poller = scheduler.pollers.get(name)
    if poller is None:
        return "There is no such check."
    if run:
        return f"Checking: {poller.label}." if scheduler.run_now(name) else f"{poller.label} cannot run now."
    if not minutes.strip().isdigit() or int(minutes) < 1:
        return "Minutes must be a whole number of 1 or more."
    poller.set_minutes(int(minutes))
    poller.set_enabled(on)
    scheduler.states[name].next_run = 0.0  # a new interval counts from now, with no restart
    return f"Saved: {poller.label}."
