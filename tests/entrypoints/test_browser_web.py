"""The browser check through the gateway (who may run it, what QA may approve) and on the ticket page."""

import json

import pytest
from fastapi.testclient import TestClient

from pokepod.application.execution.gateway import BrowserScope, RunTools
from pokepod.entrypoints import gateway as gateway_server
from pokepod.domain.shared.automation import AUTOPILOT
from pokepod.entrypoints.web.app import create_app
from tests import browser_app
from tests.application.test_cycle_automation import World
from tests.builders import board_over, git, migrated, payload, sync, ticket

SECRET = "FAKESECRET1234567890"


@pytest.fixture
def board(tmp_path):
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
    return db


def gateway(db, repo, role="qa", run_dir="", app=True):
    return gateway_server.Gateway(gateway_server.Scope({
        "POKEPOD_ROLE": role, "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(db), "POKEPOD_WORKTREE": str(repo),
        "POKEPOD_APP_CMD": browser_app.command() if app else "", "POKEPOD_RUN_DIR": str(run_dir),
        "POKEPOD_BROWSER": json.dumps({"base_root": str(repo.parent / "base")})}))


def call(g, name, args=None):
    out = g.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}})
    return out["result"]["isError"], out["result"]["content"][0]["text"]


def offered(g):
    return {t["name"] for t in g.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}


def test_dev_and_qa_have_the_tool_and_reviewers_do_not(board, tmp_path):
    from pokepod_claude_code.runner import PROFILES
    have = {role for role, spec in PROFILES.items() if "mcp__gateway__browser_check" in spec["allowed_tools"]}
    assert have == {"dev", "qa"}
    repo = browser_app.make(tmp_path / "repo")
    for role in ("pr_review", "perf_review", "performance", "pr_agent", "triage", "product", "staff"):
        g = gateway(board, repo, role)
        assert "browser_check" not in offered(g)
        error, text = call(g, "browser_check", {"targets": ["/"]})
        assert error and "only the dev and QA agents" in text
    assert "browser_check" in offered(gateway(board, repo, "dev"))


def test_unsafe_targets_are_refused_before_anything_starts(board, tmp_path):
    g = gateway(board, browser_app.make(tmp_path / "repo"))
    for targets in (["/register"], ["//evil.test"], [{"path": "/", "steps": [{"action": "goto", "path": "/signup"}]}],
                    [{"path": "/", "steps": [{"action": "evaluate", "script": "1"}]}], None):
        assert call(g, "browser_check", {"targets": targets})[0], targets
    assert not (tmp_path / "base").exists()


def test_qa_cannot_approve_a_front_end_change_unseen_or_over_new_errors_unless_it_explains(board, tmp_path):
    repo = browser_app.make(tmp_path / "repo", browser_app.BROKEN, broken_api=True)
    run_dir = tmp_path / "runs" / "runs" / "ABC-1" / "qa-100"
    g = gateway(board, repo, run_dir=run_dir)
    error, text = call(g, "approve_ticket")
    assert error and "run browser_check" in text
    error, text = call(g, "move_ticket", {"stage": "qa_approved", "reason": "looks fine"})
    assert error and "run browser_check" in text
    error, text = call(g, "browser_check", {"targets": ["/"], "viewports": ["mobile"]})
    assert not error, text
    told = json.loads(text)
    assert told["status"] == "ok" and "new console error" in told["summary"] and SECRET not in text
    assert told["comment_line"].startswith(f"Browser check {told['id']}:")
    assert (run_dir / "browser" / "report.json").exists()
    error, text = call(g, "approve_ticket")
    assert error and f"Browser check {told['id']} explained:" in text
    call(g, "post_comment", {"body": f"{told['comment_line']}\nBrowser check {told['id']} explained: these errors are "
                                     "the feature flag the ticket asks for, seen on purpose."})
    error, text = call(g, "approve_ticket")
    assert not error, text


def test_a_back_end_change_needs_no_browser_check(board, tmp_path):
    repo = browser_app.make(tmp_path / "repo")  # the page is the same: only notes.txt changed
    error, text = call(gateway(board, repo), "approve_ticket")
    assert not error, text


def test_without_an_app_command_nothing_is_required(board, tmp_path):
    repo = browser_app.make(tmp_path / "repo", browser_app.BROKEN)
    error, text = call(gateway(board, repo, app=False), "approve_ticket")
    assert not error, text


def test_qa_without_the_granted_tool_is_not_asked_for_a_check_it_cannot_run():
    from pokepod.entrypoints.gateway import Scope
    env = {"POKEPOD_ROLE": "qa", "POKEPOD_KEY": "ABC-1", "POKEPOD_APP_CMD": "serve", "POKEPOD_DB": "x"}
    assert Scope(env).browser.app_configured
    assert Scope({**env, "POKEPOD_TOOLS": "start_app,browser_check"}).browser.app_configured
    assert not Scope({**env, "POKEPOD_TOOLS": "start_app,approve_ticket"}).browser.app_configured


def test_a_dev_run_tells_the_gateway_where_its_checks_go(tmp_path):
    from pokepod.domain.execution import agent_run
    env = agent_run.gateway_env(role="dev", key="A-1", db_path="d", worktree=tmp_path, test_cmd="", app_cmd="x", app_url="",
                                bot_email="", credentials_path="", regression_url="", on_dev=False, run_dir="/r/dev-1",
                                browser='{"base_root": "/b"}')
    scope = gateway_server.Scope(env)
    assert scope.browser.run_dir == "/r/dev-1" and scope.browser.base_root == "/b" and scope.browser.app_configured
    other = agent_run.gateway_env(role="pr_review", key="A-1", db_path="d", worktree=tmp_path, test_cmd="", app_cmd="x",
                                  app_url="", bot_email="", credentials_path="", regression_url="", on_dev=False,
                                  run_dir="/r", browser="{}")
    assert "POKEPOD_BROWSER" not in other


# --- the ticket page and the PokeRun ------------------------------------------------------------

def world(tmp_path, approval=True):
    w = World(tmp_path, AUTOPILOT, pokerun_approval=approval, test_cmd="true")
    config = w.container.config()
    config.agents.app_cmd = browser_app.command()
    w.container.save_config(config)
    return w


def checked(w, branch=browser_app.BROKEN, key="ABC-1", broken_api=False):
    """A ticket whose branch has an app with a front-end change that QA checked, approved, and moved on."""
    settings = w.container.settings()
    repo = settings.repo_path()
    (repo / "server.py").write_text(browser_app.SERVER)
    (repo / "index.html").write_text(browser_app.PAGE.format(**browser_app.CLEAN))
    git(["add", "-A"], repo)
    git(["commit", "-q", "-m", "the app"], repo)
    worktree = w.do(lambda s: s.workspace(settings).ensure_worktree(key))
    (worktree / "index.html").write_text(browser_app.PAGE.format(**branch))
    (worktree / "notes.txt").write_text("a back-end change\n")
    if broken_api:
        (worktree / "broken").write_text("1")
    git(["add", "-A"], worktree)
    git(["commit", "-q", "-m", f"{key}: new look"], worktree)
    run_dir = settings.runs_dir / "runs" / key / "qa-100"
    run_dir.mkdir(parents=True)
    (run_dir / "gateway.json").write_text("not for the page")

    def check(s):
        tools = RunTools(
            role="qa", key=key, commands=s.tickets, queries=s.queries,
            toolbox=w.container.run_toolbox(worktree=worktree, key=key),
            app=w.container.app_session(role="qa", worktree=worktree, app_cmd=settings.app_cmd),
            browser=BrowserScope(run_dir=str(run_dir), base_root=str(settings.runs_dir / "browser-base"), app_configured=True))
        return tools.browser_check(["/"], ["desktop", "mobile"])
    told = w.do(check)

    def approve(s):
        for role in ("pr_review", "perf_review", "qa"):
            s.tickets.record_approval(key, role, git(["rev-parse", "HEAD"], worktree))
        s.tickets.record_note(key, "user", "adopted", "test")
        s.tickets.move_stage(key, "qa_approved", "user", "works")
    w.do(approve)
    return told


def client_of(w):
    c = w.container
    return TestClient(create_app(config_path=c.config_path, db_path=c.db_path, webhook_token="t", plugins=c.plugins))


def section(page, name):
    return page[page.find(f'id="{name}"'):].split("</section>")[0]


def test_the_ticket_page_shows_the_viewer_the_tables_and_serves_only_the_checks_files(tmp_path):
    w = world(tmp_path)
    told = checked(w, broken_api=True)
    client = client_of(w)
    page = client.get("/sprints/ticket/ABC-1").text
    shown = section(page, "browser-check")
    for words in ("Browser check", told["id"], "Before (main, ", "After (pp-ABC-1, ", "Side by side", "Slider", "Difference",
                  "Browser console", "Network", "App server log", "new console error", "failed request", "Download", "% changed"):
        assert words in shown, words
    assert SECRET not in page
    base = "/sprints/ticket/ABC-1/browser/qa-100"
    image = client.get(f"{base}/file/after-t0-page-desktop.png")
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    assert image.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"{base}/file/report.json").headers["content-type"].startswith("text/plain")
    assert client.get(f"{base}/bundle.zip").content[:2] == b"PK"
    for bad in (f"{base}/file/..%2Fgateway.json", f"{base}/file/gateway.json", "/sprints/ticket/ABC-1/browser/..%2F..%2F/file/report.json",
                "/sprints/ticket/ABC-1/browser/qa-999/bundle.zip"):
        assert client.get(bad).status_code == 404, bad


def test_the_page_says_no_visual_change_and_shows_no_images(tmp_path):
    w = world(tmp_path)
    checked(w, browser_app.CLEAN | {"extra": "<!-- back end only -->"})
    shown = section(client_of(w).get("/sprints/ticket/ABC-1").text, "browser-check")
    assert "No visual change: desktop, mobile." in shown and "bc-frame\"><img" not in shown


def test_the_plan_lists_qas_pages_and_a_person_can_edit_or_remove_them(tmp_path):
    w = world(tmp_path)
    checked(w, browser_app.CLEAN)
    client = client_of(w)
    shown = section(client.get("/sprints/ticket/ABC-1").text, "pokerun")
    assert "browser check: /" in shown and "the pages QA checked" in shown and "starts your app twice" in shown
    data = {"commands": "true", "has_browser": "1"}
    r = client.post("/sprints/ticket/ABC-1/pokerun/edit", data={**data, "browser": "/ | evaluate fetch()"})
    assert "not saved, the browser check" in r.text
    r = client.post("/sprints/ticket/ABC-1/pokerun/edit", data={**data, "browser": "/ | click #open"})
    shown = section(r.text, "pokerun")
    assert "browser check: / | click #open" in shown and "pages set by you" in shown
    r = client.post("/sprints/ticket/ABC-1/pokerun/edit", data={**data, "browser": ""})
    assert "browser check:" not in section(r.text, "pokerun")


def test_with_approval_off_the_pokerun_runs_only_the_configured_command(tmp_path):
    w = world(tmp_path, approval=False)
    checked(w, browser_app.CLEAN)
    settings = w.container.settings()
    plan = w.do(lambda s: s.integration(settings).plan("ABC-1", settings.test_cmd))
    assert [c["kind"] for c in plan["checks"]] == ["command"]


@pytest.mark.parametrize("branch,passes", [(browser_app.CLEAN, True), (browser_app.BROKEN, False)])
def test_an_approved_browser_check_runs_in_the_pokerun_and_new_errors_fail_it(tmp_path, branch, passes):
    from tests.application.test_pokerun_approval import approve, result
    w = world(tmp_path)
    checked(w, branch)
    approve(w)
    settings = w.container.settings()
    assert w.do(lambda s: s.integration(settings).try_ticket("ABC-1", settings.test_cmd)) is passes
    runs = result(w)["runs"]
    assert [r["command"] for r in runs] == ["true", "browser check"] and (runs[1]["exit_code"] == 0) is passes
    assert w.stage() == ("ready_to_dispatch" if passes else "qa_approved")
    shown = section(client_of(w).get("/sprints/ticket/ABC-1").text, "browser-check")
    assert "PokeRun ·" in shown and "PokeRun checkout" in shown
    assert not list((settings.runs_dir / "browser-base").iterdir())
