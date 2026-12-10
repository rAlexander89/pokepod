"""Issue 94: the app a ticket is about is chosen from what it changes, and agents are told how each app runs."""
import json
import os
import shlex
import sys
import threading
import http.server

import pytest
from fastapi.testclient import TestClient

from pokepod.adapters.env import app_probe
from pokepod.adapters.runner.toolbox import AppSettings, LocalAppSession
from pokepod.domain.workspace import app_registry as reg
from pokepod.entrypoints import gateway as gateway_server
from pokepod.entrypoints.web.app import create_app
from tests import browser_app
from tests.builders import make_container, payload, set_stage, sync, ticket
from tests.entrypoints.test_browser_web import call
from tests.domain.test_app_registry import PKGS

APPS = [reg.app("idp-web", root="idp/web", command="pnpm --filter refi-idp-web run dev --port {port}"),
        reg.app("link", root="apps/link", command="pnpm --filter @x/link run start --port {port}",
                route="/calculators", notes="Scenarios is under a loan")]


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo = browser_app.make(tmp_path / "repo")
    container = make_container(tmp_path, repo=repo, forge="", usage_prediction=False)
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1")]))
        set_stage(s.conn, "ABC-1", "ready_for_qa")
    monkeypatch.setenv("POKEPOD_CONFIG", str(container.config_path))
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins),
                        base_url="http://127.0.0.1")
    return container, client, repo


def gateway(container, repo, *, apps=APPS, changed=(), role="qa"):
    s = container.settings()
    state = {"apps": apps, "answers": dict(s.app_answers), "notes": {k: list(v) for k, v in s.app_notes}}
    g = gateway_server.Gateway(gateway_server.Scope({
        "POKEPOD_ROLE": role, "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(container.db_path), "POKEPOD_WORKTREE": str(repo),
        "POKEPOD_APPS": json.dumps(state)}))
    g._toolbox.changed_files = lambda: list(changed)
    g._app._packages = lambda: PKGS
    return g


def flags(container):
    with container.session() as s:
        return s.tickets.open_questions("ABC-1")


def test_describe_app_names_the_app_the_changes_belong_to_and_the_ticket_page_says_why(world):
    container, client, repo = world
    g = gateway(container, repo, changed=["apps/link/src/pages/calculators.astro"])
    error, text = call(g, "describe_app")
    out = json.loads(text)
    assert not error and out["app"] == "link" and "apps/link" in out["reason"] and out["route"] == "/calculators"
    assert out["notes"] == "Scenarios is under a loan" and out["sign_in"] is False
    page = client.get("/sprints/ticket/ABC-1").text
    assert "QA tests the <b>link</b> app for this ticket" in page and "apps/link" in page


def test_a_shared_package_asks_the_person_once_and_the_answer_is_remembered(world):
    container, client, repo = world
    container.upsert_app(APPS[0])
    container.upsert_app(APPS[1])
    g = gateway(container, repo, changed=["packages/ui/button.tsx"])
    error, text = call(g, "start_app")
    assert error and "asked which app" in text
    [asked] = flags(container)
    card = asked["card"]
    assert card["kind"] == "question" and card["action"] == "choose_app" and card["package"] == "@x/ui"
    assert sorted(card["options"]) == ["idp-web", "link"]
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Which app should QA test for ABC-1?" in page
    client.post("/sprints/ticket/ABC-1/answer", data={"answer": "link", "seen": card["summary"]}, follow_redirects=False)
    assert dict(container.settings().app_answers) == {"@x/ui": "link"} and flags(container) == []
    again = gateway(container, repo, changed=["packages/ui/other.tsx"])  # the next run, a different file of the package
    assert json.loads(call(again, "describe_app")[1])["app"] == "link"
    assert flags(container) == []  # not asked a second time


def test_a_backend_only_change_skips_the_browser_check_without_a_flag_and_says_so(world):
    container, client, repo = world
    g = gateway(container, repo, changed=["idp/api/src/handler.ts"])
    error, text = call(g, "browser_check", {"targets": ["/"]})
    out = json.loads(text)
    assert not error and out["skipped"] and "no app is affected" in out["reason"]
    assert flags(container) == [] and g._run(lambda t: t._browser_is_possible()) is False
    assert "no app is affected" in client.get("/sprints/ticket/ABC-1").text and "QA did not open an app" in client.get("/sprints/ticket/ABC-1").text
    described = json.loads(call(g, "describe_app")[1])
    assert described["app"] is None and described["skip"]  # the plan can say no browser check is needed


def test_an_app_marked_cannot_be_tested_locally_is_skipped_without_a_flag_and_the_ticket_says_why(world):
    container, client, repo = world
    apps = [APPS[0], reg.app("link", root="apps/link", command="x", untestable=True, reason="needs AWS through sst bind")]
    g = gateway(container, repo, apps=apps, changed=["apps/link/a.ts"])
    for tool in ("start_app", "browser_check"):
        error, text = call(g, tool, {"targets": ["/"]})
        out = json.loads(text)
        assert not error and out["skipped"] and "needs AWS through sst bind" in out["reason"]
    assert flags(container) == [] and g._run(lambda t: t._browser_is_possible()) is False
    assert "needs AWS through sst bind" in client.get("/sprints/ticket/ABC-1").text


def test_an_install_with_one_saved_command_behaves_as_before(world, tmp_path):
    container, client, repo = world
    container.set_project_commands(app_cmd="npm run dev -- --port {port}", app_url="")
    s = container.settings()
    assert s.app_cmd == "npm run dev -- --port {port}"
    assert [a["name"] for a in s.apps] == ["default"] and s.apps[0]["command"] == "npm run dev -- --port {port}"
    assert container.apps_view()["registered"] is False and container.config().agents.apps == []
    g = gateway(container, repo, apps=list(s.apps), changed=["anything/at/all.py"])
    assert json.loads(call(g, "describe_app")[1])["app"] == "default"  # every change selects the one app
    container.set_project_commands(app_cmd="none")
    assert container.settings().apps[0]["untestable"] is True and container.browser_checks_off()


def test_the_missing_app_setting_flag_names_the_person_and_links_to_the_apps_with_no_report_action(world):
    container, client, repo = world
    g = gateway(container, repo, apps=[reg.app("link", root="apps/link", command="x", email_env="NO_SUCH_EMAIL_VAR",
                                                 password_env="NO_SUCH_PASSWORD_VAR")], changed=["apps/link/a.ts"])
    g._app._sessions.clear()
    error, text = call(g, "start_app")  # the command `x` is not a program: that is its own flag, about the app command
    assert error and "could not be started" in text
    error, text = call(g, "bot_login")
    assert error and "NO_SUCH_EMAIL_VAR" in text and "NO_SUCH_PASSWORD_VAR" in text
    [asked] = [f for f in flags(container) if f["card"]["action"] == "set_app_login"]
    assert asked["card"]["who_fixes"] == "person" and asked["card"]["action"] == "set_app_login"
    page = client.get("/sprints/ticket/ABC-1").text
    assert "You can fix this" in page and 'href="/settings/apps"' in page
    assert "Report this as a Pokepod issue" not in page and "maintainer" not in page.split('id="needs-you"')[1].split("</section>")[0]


def serve(handler):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_the_sign_in_account_comes_from_the_named_variables_and_its_value_is_never_stored(world, monkeypatch, tmp_path):
    container, client, repo = world
    seen = []

    class Login(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.rfile.read(int(self.headers["Content-Length"])).decode())
            self.send_response(303)
            self.send_header("Location", "/home")
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = serve(Login)
    monkeypatch.setenv("LINK_TEST_EMAIL", "qa@example.test")
    monkeypatch.setenv("LINK_TEST_PASSWORD", "s3cret-pw-value-9876")
    session = LocalAppSession(AppSettings(role="qa", worktree=repo, app_name="link", email_env="LINK_TEST_EMAIL",
                                          password_env="LINK_TEST_PASSWORD"))
    session._external = f"http://127.0.0.1:{srv.server_address[1]}"
    assert session.bot_login() == {"logged_in": True}
    srv.shutdown()
    assert "s3cret-pw-value-9876" in seen[0] and "qa%40example.test" in seen[0]  # it reached the app, and only the app
    container.upsert_app(reg.app("link", root="apps/link", command="x", email_env="LINK_TEST_EMAIL",
                                 password_env="LINK_TEST_PASSWORD"))
    for path in (container.db_path, container.config_path):
        assert b"s3cret-pw-value-9876" not in open(path, "rb").read()
    assert "LINK_TEST_PASSWORD" in open(container.config_path).read()  # the NAME is what is kept
    monkeypatch.delenv("LINK_TEST_PASSWORD")
    with pytest.raises(ValueError, match="LINK_TEST_PASSWORD"):
        session.bot_login()


def test_a_server_error_on_the_home_page_is_a_cloud_credentials_failure_not_a_working_app(tmp_path):
    script = tmp_path / "serve.py"
    script.write_text(
        "import http.server, os\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(500); self.end_headers()\n"
        "        self.wfile.write(b'Cannot access bound resources: sst/node is not loaded')\n"
        "    def log_message(self, *a): pass\n"
        "http.server.ThreadingHTTPServer(('127.0.0.1', int(os.environ['PORT'])), H).serve_forever()\n")
    result = app_probe.prove(f"{shlex.quote(sys.executable)} {script}", repo=str(tmp_path), timeout=20, shoot=lambda *_: "")
    assert result["ok"] is False and result["cause"] == "cloud" and result["needs"] == "cloud"
    assert "cloud credentials" in result["message"] and "HTTP 500" in result["message"]


def test_the_page_that_the_feature_lives_at_is_checked_too(tmp_path):
    script = tmp_path / "serve.py"
    script.write_text(
        "import http.server, os\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200 if self.path == '/' else 302); self.send_header('Location', '/login'); self.end_headers()\n"
        "    def log_message(self, *a): pass\n"
        "http.server.ThreadingHTTPServer(('127.0.0.1', int(os.environ['PORT'])), H).serve_forever()\n")
    result = app_probe.prove(f"{shlex.quote(sys.executable)} {script}", repo=str(tmp_path), timeout=20, route="/calculators",
                             shoot=lambda *_: "")
    assert result["ok"] is False and result["cause"] == "login" and "/calculators" in result["message"]


def test_a_saved_app_note_is_in_the_next_qa_runs_task(world):
    from tests.application.test_agent_run import Prompts, Queries, Runner, Workspace, detail
    from pokepod.application.board.tickets import TicketCommands
    from pokepod.application.execution.agent import AgentRunService
    from pathlib import Path
    from tests.fakes import MemoryAgentRuns, MemoryBoardState, MemoryBoardUnitOfWork
    from pokepod.bootstrap import build_event_bus
    container, client, repo = world
    container.upsert_app(APPS[1])
    # the person answers a flag about the app: "use the staging stage for link"
    from pokepod.domain.board import flag_card
    card = flag_card.make("stuck", "link needs a stage", "Set the app command and URL for this repo", who_fixes="person",
                          action="set_app", app="link")
    with container.session() as s:
        s.tickets.set_flag("ABC-1", "needs-human", "qa", card["summary"], card=card)
    client.post("/sprints/ticket/ABC-1/answer", data={"answer": "use the staging stage for link", "seen": card["summary"]},
                follow_redirects=False)
    assert container.settings().app_notes == (("link", ("use the staging stage for link",)),)
    state = MemoryBoardState()
    state.add_ticket("K-1", "ready_for_qa")
    runner = Runner()
    svc = AgentRunService(commands=TicketCommands(lambda: MemoryBoardUnitOfWork(state), lambda: 1000.0, build_event_bus()),
                          queries=Queries(detail("ready_for_qa")), runs=MemoryAgentRuns(), workspace=Workspace(),
                          runner=runner, prompts=Prompts(), runs_dir=Path("/runs"), clock=lambda: 1000.0)
    s = container.settings()
    svc.run("qa", "K-1", access=True, model="m", apps=s.apps, app_answers=s.app_answers, app_notes=s.app_notes)
    task = runner.requests[0].prompt
    assert "use the staging stage for link" in task and "Scenarios is under a loan" in task and "describe_app" in task
    assert "POKEPOD_APPS" in runner.requests[0].gateway_env
    svc.run("staff", "K-1", access=True, model="m", apps=s.apps, app_answers=s.app_answers, app_notes=s.app_notes)
    assert "describe_app" not in runner.requests[1].prompt  # only the roles that open apps are told


def test_the_apps_page_lists_saves_and_removes_apps_and_never_shows_an_account(world):
    container, client, repo = world
    page = client.get("/settings/apps").text
    assert "Apps" in page and "Add an app" in page
    saved = client.post("/settings/apps/save", data={"name": "link", "root": "apps/link", "command": "x --port {port}",
                                                     "password_env": "LINK_PW", "email_env": "LINK_EM", "notes": "n"},
                        follow_redirects=False)
    assert saved.status_code == 303
    assert [a["name"] for a in container.settings().apps] == ["link"]
    bad = client.post("/settings/apps/save", data={"name": "x", "password_env": "my actual password!"})
    assert "NAME of an environment variable" in bad.text
    client.post("/settings/apps/remove", data={"name": "link"}, follow_redirects=False)
    assert container.config().agents.apps == []


def test_installs_with_several_plain_apps_and_no_command_are_asked_to_set_them_up(tmp_path):
    repo = tmp_path / "mono"
    for rel, name, script in (("idp/web", "idp-web", "vite"), ("apps/link", "link", "astro dev")):
        (repo / rel).mkdir(parents=True)
        (repo / rel / "package.json").write_text(json.dumps({"name": name, "scripts": {"dev": script}}))
    (repo / "package.json").write_text(json.dumps({"name": "root", "workspaces": ["idp/*", "apps/*"]}))
    container = make_container(tmp_path, repo=repo, forge="", usage_prediction=False)
    assert container.apps_to_set_up() is True
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins), base_url="http://127.0.0.1")
    assert "Set up your apps" in client.get("/settings").text
    found = {a["name"]: a["root"] for a in container.apps_view()["found"]}
    assert found == {"idp-web": "idp/web", "link": "apps/link"}
    client.post("/settings/apps/skip", follow_redirects=False)
    assert container.apps_to_set_up() is False
    (tmp_path / "again").mkdir()
    container2 = make_container(tmp_path / "again", repo=repo, forge="", usage_prediction=False, app_cmd="npm run dev")
    assert container2.apps_to_set_up() is False  # a typed command is a choice already made
