"""The chips in a real browser, at a laptop width and a narrow one: none wraps, and table rows stay one line high.

Skipped where Playwright or its Chromium is not installed. With POKEPOD_SHOTS=<dir> it also writes screenshots there."""
import os
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from pokepod.adapters.config import workspace as cfgmod
from pokepod.bootstrap import Container
from pokepod.domain.delivery import review
from pokepod.entrypoints.web import activity
from pokepod.entrypoints.web.app import create_app
from tests.builders import board_over, migrated, payload, set_stage, sync, ticket

playwright = pytest.importorskip("playwright.sync_api")

TICKETS = (  # stage, Jira status, summary
    ("ready_for_dev", "Ready for Dev", "Export the monthly usage report as CSV from the billing page"),
    ("pr_in_review", "In Progress", "Retry webhook deliveries with backoff"),
    ("plan_review", "Ready for Dev", "Let admins rename a workspace"),
    ("dispatched", "In review", "Cache the permissions lookup"),
    ("done", "Done", "Fix the date shown on invoices"),
    ("in_dev", "Blocked", "Import contacts from a spreadsheet"),
)


@pytest.fixture
def served(tmp_path, monkeypatch):
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket(f"ABC-{i}", status=status, summary=summary)
                                      for i, (_, status, summary) in enumerate(TICKETS, 1)]
                             + [ticket("ABC-9", status="Backlog", sprint_id=None, summary="A backlog idea nobody started")]))
        for i, (stage, _, _) in enumerate(TICKETS, 1):
            set_stage(b.conn, f"ABC-{i}", stage)
    path = tmp_path / "workflow.json"
    config = cfgmod.Config()
    config.set_claude_code_access(True)
    config.agents.plan_for_ready_tickets = False
    cfgmod.save(config, path)
    with Container(db, path).session() as s:
        s.tickets.set_flag("ABC-6", "needs-human", "dev", "the spreadsheet format is not specified")
        s.tickets.record_note("ABC-4", "harness", "pr", "https://github.com/acme/app/pull/7")
        s.tickets.record_note("ABC-4", "harness", review.STATE, review.encode({
            "state": "OPEN", "decision": "CHANGES_REQUESTED", "approvals": 1, "ready": False, "blockers": [], "policy": {}}))
    monkeypatch.setitem(activity._state, "running", "ABC-2 pr_review")
    monkeypatch.setitem(activity._state, "started_at", time.time())
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(config_path=path, db_path=db, webhook_token="t"), port=port,
                                           log_level="warning", timeout_graceful_shutdown=1))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(5)


MEASURE = """() => [...document.querySelectorAll('.chip')].filter(c => c.offsetParent).map(c => {
  const text = c.querySelector('.chip-txt');
  return {title: c.title, height: c.getBoundingClientRect().height, lines: text.getClientRects().length,
          text: text.getBoundingClientRect().height, cut: text.scrollWidth > text.clientWidth}; })"""
PAGES = {"sprint": "/board/sprints/101", "board": "/agents", "ticket": "/sprints/ticket/ABC-4", "backlog": "/board/backlog"}


def test_no_chip_wraps_and_sprint_rows_stay_one_line(served):
    shots = os.environ.get("POKEPOD_SHOTS")
    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"Chromium is not available: {e}")
        for width in (1280, 900):
            page = browser.new_page(viewport={"width": width, "height": 800})
            page.route("**/unpkg.com/**", lambda route: route.abort())
            for name, url in PAGES.items():
                page.goto(served + url, wait_until="domcontentloaded")
                chips = page.evaluate(MEASURE)
                assert chips, f"{name} shows no chip"
                for c in chips:
                    assert c["height"] == 22 and c["lines"] == 1 and c["text"] <= 18, f"{name} at {width}: {c}"
                if name == "sprint":
                    rows = page.eval_on_selector_all(".sprint-tickets tr:has(td)", "r => r.map(x => x.offsetHeight)")
                    assert rows and max(rows) <= 46, f"rows at {width}: {rows}"
                assert page.evaluate("() => document.documentElement.scrollWidth") <= width, f"{name} scrolls sideways"
                if shots:
                    suffix = "" if width == 1280 else f"-{width}"
                    page.screenshot(path=str(Path(shots) / f"chips-{name}{suffix}.png"), animations="disabled")
            page.close()
        browser.close()
