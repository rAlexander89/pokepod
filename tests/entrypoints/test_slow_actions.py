"""Every POST route is known to be slow or quick (#154), so a new slow button cannot ship without a loading state, and the
server says what is still running."""
import threading
import time

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from pokepod.adapters.config import workspace as cfgmod
from pokepod.bootstrap import Container
from pokepod.domain.workspace import setup_steps as steps
from pokepod.application.workspace.setup import CheckResult
from pokepod.entrypoints.web import slow
from pokepod.entrypoints.web.app import create_app
from tests.builders import migrated

PLUGIN_ROUTES = {"/agents-admin/create", "/agents-admin/{agent_id}", "/pr-reviews/{draft_id}", "/pr-reviews/check",
                 "/pr-reviews/cost-seen", "/webhooks/github"}  # a plugin that is off here still has its routes listed


def app_in(tmp_path):
    path = tmp_path / "workflow.json"
    cfgmod.save(cfgmod.Config(), path)
    return create_app(config_path=path, db_path=migrated(tmp_path), webhook_token="t")


def test_every_post_route_is_marked_slow_or_quick(tmp_path):
    posts = {r.path for r in app_in(tmp_path).routes if isinstance(r, APIRoute) and "POST" in r.methods}
    unmarked = sorted(posts - set(slow.SLOW) - slow.QUICK)
    assert unmarked == [], f"add each to SLOW (with its words and expected time) or QUICK in entrypoints/web/slow.py: {unmarked}"
    gone = sorted((set(slow.SLOW) | slow.QUICK) - posts - PLUGIN_ROUTES - {s for s in slow.SLOW if s.startswith("/setup/")})
    assert gone == [], f"listed in slow.py but no longer served: {gone}"
    assert not set(slow.SLOW) & slow.QUICK


def test_each_slow_action_has_a_verb_a_sentence_and_a_time():
    for path, action in slow.SLOW.items():
        assert action.verb.endswith("…") and action.doing.endswith(".") and action.seconds > 0, path


def test_every_testable_setup_step_is_slow_with_its_own_words():
    for step in steps.STEPS:
        if step.test:
            assert slow.match(f"/setup/{step.id}/test") is not slow.SLOW["/setup/{step}/test"], step.id
    assert slow.match("/setup/jira/save").verb == "Reading the board…"
    assert slow.match("/setup/repos/save") is None and slow.match("/setup/jira/skip") is None


def test_the_server_says_what_is_still_running_and_the_page_opened_again_does_too(tmp_path, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(Container, "_check_machine", lambda self: (release.wait(10), CheckResult(True))[1])
    app = app_in(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        press = threading.Thread(target=lambda: client.post("/setup/machine/test",
                                                            headers={"Referer": "http://127.0.0.1/setup/machine"}))
        press.start()
        deadline = time.time() + 5
        while not client.get("/busy?page=/setup/machine").json()["running"] and time.time() < deadline:
            time.sleep(0.05)
        now = client.get("/busy?page=/setup/machine").json()["running"]
        assert now[0]["verb"] == "Checking this machine…"
        page = client.get("/setup/machine").text
        assert 'id="still-running"' in page and "/setup/machine/enable-claude-code\"" not in page
        release.set()
        press.join(10)
        assert client.get("/busy?page=/setup/machine").json()["running"] == []
        assert 'id="still-running"' not in client.get("/setup/machine").text
