"""#117 D6 end to end: QA's flag says exactly what the person must do when it cannot sign in alone, `signin` saves the session
the person made (never shown, never in a note), and the Apps page lets the person choose how QA signs in."""
import http.server
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from pokepod.adapters.browser import session_store
from pokepod.domain.workspace import app_registry as reg
from pokepod.entrypoints.web.app import create_app
from tests import browser_app
from tests.builders import make_container, payload, set_stage, sync, ticket
from tests.entrypoints.test_apps_by_change import flags, gateway
from tests.entrypoints.test_browser_web import call

TOKEN = "SESSION-S3NTINEL-0123456789"


class Quiet(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(302 if "sid=" not in (self.headers.get("Cookie") or "") else 200)
        if self.path != "/":
            self.send_header("Location", "/login")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo = browser_app.make(tmp_path / "repo")
    container = make_container(tmp_path, repo=repo, forge="", usage_prediction=False)
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1")]))
        set_stage(s.conn, "ABC-1", "ready_for_qa")
    monkeypatch.setenv("POKEPOD_CONFIG", str(container.config_path))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins), base_url="http://127.0.0.1")
    yield container, client, repo, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_qa_with_no_saved_session_asks_the_person_with_the_exact_command_and_never_tries_another_way(world):
    container, client, repo, url = world
    g = gateway(container, repo, apps=[reg.app("shop", url=url, login={"how": "session"})], changed=[])
    g._app._sessions.clear()
    assert not call(g, "start_app")[0]
    error, text = call(g, "bot_login")
    assert error and "no signed-in session for the shop app" in text and "pokepod app signin shop" in text
    assert "Do not flag it again" in text
    [asked] = [f for f in flags(container) if f["card"]["action"] == "set_app_login"]
    assert asked["card"]["who_fixes"] == "person" and asked["card"]["app"] == "shop"
    assert "no signed-in session" in asked["card"]["summary"]
    assert "pokepod app signin shop" in json.dumps(asked["card"]) and "never types your password or a code" in json.dumps(asked["card"])
    page = client.get("/sprints/ticket/ABC-1").text
    assert "pokepod app signin shop" in page


def test_signin_saves_the_session_the_person_made_and_records_how_qa_signs_in_without_the_secret(world, tmp_path):
    container, client, repo, url = world
    container.upsert_app(reg.app("shop", url=url))
    seen = {}

    def browse(address):  # the person signs in, in a real browser; Pokepod gets the cookies and nothing else
        seen["url"] = address
        return {"cookies": [{"name": "sid", "value": TOKEN, "domain": "127.0.0.1", "path": "/", "expires": time.time() + 3600}]}

    done = container.signin_app("shop", url, browse=browse)
    assert done == {"saved": 1, "address": url} and seen["url"] == url
    path = session_store.path_for(tmp_path, "shop")
    mine = container.session_file("shop")
    assert mine.endswith("sessions/shop.json") and oct(__import__("os").stat(mine).st_mode & 0o777) == "0o600"
    assert container.session_view("shop")["state"] == "saved"
    assert next(a for a in container.settings().apps if a["name"] == "shop")["login"]["how"] == "session"
    note = json.dumps(container._scout().note("shop"))
    assert "pokepod app signin shop" in note and TOKEN not in note and TOKEN not in json.dumps(done)
    assert TOKEN not in client.get("/settings/apps").text
    assert container.forget_session("shop") and container.session_view("shop")["state"] == "none"


def test_after_signin_qa_signs_in_with_that_session_and_when_it_runs_out_the_flag_says_so(world):
    container, client, repo, url = world
    container.upsert_app(reg.app("shop", url=url))
    container.signin_app("shop", url, browse=lambda a: {"cookies": [
        {"name": "sid", "value": TOKEN, "domain": "127.0.0.1", "path": "/", "expires": time.time() + 3600}]})
    apps = [a for a in container.settings().apps if a["name"] == "shop"]
    g = gateway(container, repo, apps=apps, changed=[])
    g._app._sessions.clear()
    assert not call(g, "start_app")[0]
    error, text = call(g, "bot_login")
    assert not error and "logged_in" in text and TOKEN not in text
    # the cookie runs out
    session_store.save(session_store.path_for(container.db_path.parent, "shop"), {"cookies": [
        {"name": "sid", "value": TOKEN, "domain": "127.0.0.1", "path": "/", "expires": time.time() - 10}]})
    g2 = gateway(container, repo, apps=apps, changed=[])
    g2._app._sessions.clear()
    call(g2, "start_app")
    error, text = call(g2, "bot_login")
    assert error and "has expired" in text and "pokepod app signin shop" in text and TOKEN not in text


def test_the_apps_page_shows_how_qa_signs_in_and_saves_the_choice(world):
    container, client, repo, url = world
    container.upsert_app(reg.app("shop", url=url, login={"how": "session"}))
    page = client.get("/settings/apps").text
    assert "How QA signs in" in page and "pokepod app signin shop" in page and "no session yet" in page
    saved = client.post("/settings/apps/save", data={"name": "shop", "url": url, "login_how": "json", "login_path": "/api/auth/login",
                                                     "login_user": "email", "login_password": "password", "replacing": "shop"},
                        follow_redirects=False)
    assert saved.status_code in (200, 303)
    assert next(a for a in container.settings().apps if a["name"] == "shop")["login"] == {
        "how": "json", "path": "/api/auth/login", "user_field": "email", "password_field": "password"}
    bad = client.post("/settings/apps/save", data={"name": "shop", "url": url, "login_how": "json", "login_path": "https://evil.test/x",
                                                   "replacing": "shop"})
    assert "another site" in bad.text or "path on the app itself" in bad.text
    assert next(a for a in container.settings().apps if a["name"] == "shop")["login"]["path"] == "/api/auth/login"
