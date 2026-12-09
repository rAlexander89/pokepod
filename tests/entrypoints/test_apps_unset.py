"""Issue 100: a repo with several apps and none set up. Nothing is tested from a guess, the flag blames the right party and
leads to the setup, and onboarding and upgrade catch it. A fake repo shaped like rcc, with fake runners."""
import json

import pytest
from fastapi.testclient import TestClient

from pokepod.entrypoints import gateway as gateway_server
from pokepod.entrypoints.web.app import create_app
from tests import browser_app
from tests.builders import make_container, payload, set_stage, sync, ticket
from tests.entrypoints.test_browser_web import call

RCC = {
    "package.json": {"name": "rcc", "private": True, "workspaces": ["idp/*", "apps/*"],
                     "scripts": {"start": "pnpm build:shared-dotnet && sst dev"}},
    "idp/web/package.json": {"name": "@loanpal/refi-idp-web", "scripts": {"dev": "vite"}},
    "apps/link/package.json": {"name": "@loanpal/link", "scripts": {"start": "astro dev",
                                                                  "dev": "cross-env TEST_MODE=true sst bind astro dev --stage dev"}},
    "idp/api/package.json": {"name": "@loanpal/idp-api", "scripts": {"dev": "vite --port 4000"}},
}
LINK_FILES = ["apps/link/src/pages/calculators.astro"]


def rcc(repo):
    for rel, data in RCC.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
    return repo


@pytest.fixture
def bare(tmp_path, monkeypatch):
    """An install whose repo holds several apps: no web app has started yet, so nothing has been said."""
    repo = rcc(browser_app.make(tmp_path / "repo"))
    container = make_container(tmp_path, repo=repo, forge="", usage_prediction=False)
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1")]))
        set_stage(s.conn, "ABC-1", "ready_for_qa")
    monkeypatch.setenv("POKEPOD_CONFIG", str(container.config_path))
    return container, repo


@pytest.fixture
def world(bare):
    container, repo = bare
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins),
                        base_url="http://127.0.0.1")
    return container, client, repo


def gateway(container, repo, *, changed=LINK_FILES, role="qa", app_cmd=""):
    s = container.settings()
    state = {"apps": list(s.apps), "unset": list(s.apps_unset), "candidates": list(s.app_candidates),
             "answers": dict(s.app_answers), "notes": {k: list(v) for k, v in s.app_notes}}
    g = gateway_server.Gateway(gateway_server.Scope({
        "POKEPOD_ROLE": role, "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(container.db_path), "POKEPOD_WORKTREE": str(repo),
        "POKEPOD_APP_CMD": app_cmd or s.app_cmd, "POKEPOD_APPS": json.dumps(state)}))
    g._toolbox.changed_files = lambda: list(changed)
    return g


def flags(container):
    with container.session() as s:
        return s.tickets.open_questions("ABC-1")


def test_the_repo_is_seen_as_several_apps_with_none_set_up_and_no_command_is_guessed(world):
    container, _, _ = world
    assert sorted(a["name"] for a in container.apps_unset()) == ["idp-api", "link", "refi-idp-web"]
    s = container.settings()
    assert s.app_cmd == "" and s.apps == () and len(s.apps_unset) == 3  # the old guess is gone: nothing to start


def test_describe_app_says_not_configured_and_asks_and_lists_guesses_marking_the_one_the_diff_points_at(world):
    container, _, repo = world
    error, text = call(gateway(container, repo), "describe_app")
    out = json.loads(text)
    assert not error and out["configured"] is False and out["ask"] is True and out["app"] is None
    assert out["pointed"] == "link" and "guesses" in out["guesses"] and "not apps the person has set up" in out["guesses"]
    assert sorted((c["name"], c["points_here"]) for c in out["candidates"]) == [("idp-api", False), ("link", True), ("refi-idp-web", False)]
    assert all({"name", "root", "command"} <= set(c) for c in out["candidates"])


def test_a_saved_app_and_a_single_app_repo_are_not_asked_as_before(world, tmp_path):
    container, _, repo = world
    container.upsert_app({"name": "link", "root": "apps/link", "command": "pnpm --filter @loanpal/link run start --port {port}"})
    out = json.loads(call(gateway(container, repo), "describe_app")[1])
    assert out["configured"] is True and out["ask"] is False and out["app"] == "link"
    single = tmp_path / "single"
    single.mkdir()
    one = browser_app.make(single / "repo")
    (one / "package.json").write_text(json.dumps({"name": "solo", "scripts": {"dev": "vite"}}))
    other = make_container(single, repo=one, forge="", usage_prediction=False)
    assert other.apps_unset() == []
    with other.session() as t:
        sync(t.conn, payload(tickets=[ticket("ABC-1")]))
    assert json.loads(call(gateway(other, one), "describe_app")[1])["ask"] is False


def test_qa_makes_no_start_or_check_call_in_the_unconfigured_case_and_raises_one_flag_for_the_person(world):
    container, client, repo = world
    g = gateway(container, repo)
    for tool in ("start_app", "browser_check", "start_app", "bot_login"):
        error, text = call(g, tool, {"targets": ["/"]})
        assert error and "apps are not set up" in text and "the changes point at link" in text
    [asked] = flags(container)
    card = asked["card"]
    assert card["kind"] == "stuck" and card["who_fixes"] == "person" and card["ask"] == "Set up your apps"
    assert card["action"] == "set_apps" and card["app"] == "link"
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Open Settings &gt; Apps" in page and "candidate=link" in page and "Report this as a Pokepod issue" not in page


def test_dev_is_not_asked_to_test_a_guess_either(world):
    container, _, repo = world
    error, text = call(gateway(container, repo, role="dev"), "start_app")
    assert error and "apps are not set up" in text


# --- the flag: who can fix it and what to press (B) ---

EITQ = dict(kind="stuck", who_fixes="pokepod", summary="QA can't open apps/link in a browser.",
            ask="Point QA at apps/link with a bot account, or allow `pnpm --filter link exec tsc --noEmit` for run_command.",
            detail="run_command is off for the qa role: no command is allowed yet. This run has no bot account.",
            options=["Point QA app command at apps/link with a bot account", "Allow qa run_command patterns for typecheck",
                     "Verify the layout by hand and approve"])


def agent_flag(container, **card):
    from pokepod.domain.board import flag_card
    made = flag_card.make(**{**EITQ, **card})
    with container.session() as s:
        s.tickets.set_flag("ABC-1", "needs-human", "qa", made["summary"], card=made)


def card_panel(client):
    return client.get("/sprints/ticket/ABC-1").text.split('id="needs-you"')[1].split("</section>")[0]


def test_a_flag_for_an_unset_repo_names_the_person_and_offers_the_three_actions_and_no_report(world):
    import html
    container, client, _ = world
    agent_flag(container)
    panel = html.unescape(card_panel(client))
    assert "You can fix this" in panel and "its maintainer can fix" not in panel.lower()
    assert "Report this as a Pokepod issue" not in panel
    assert "Open Settings > Apps" in panel and "/settings/apps?candidate=link#set-up" in panel
    assert "Add a bot account" in panel and "/settings/apps?candidate=link#sign-in" in panel
    assert "Allow commands for qa" in panel and "commands_add=pnpm%20--filter%20link%20exec%20tsc%20--noEmit" in panel
    assert "Verify the layout by hand and approve" in panel  # a real answer stays
    assert "Point QA app command at apps/link" not in panel and "Allow qa run_command patterns" not in panel  # settings, now actions


def test_the_fixer_shown_does_not_change_if_the_agent_says_pokepod_for_a_cause_that_is_the_persons(world):
    container, client, _ = world
    agent_flag(container, who_fixes="agent")
    assert "You can fix this" in card_panel(client)
    agent_flag(container, who_fixes="pokepod", summary="QA can't open apps/link in a browser (again).")
    assert "You can fix this" in card_panel(client) and "Report this as a Pokepod issue" not in card_panel(client)


def test_a_real_pokepod_fault_still_shows_report(world):
    container, client, _ = world
    agent_flag(container, summary="The approval could not be recorded.", ask="", detail="", options=[], who_fixes="pokepod")
    panel = card_panel(client)
    assert "Report this as a Pokepod issue" in panel and "Open Settings" not in panel


def test_an_open_flag_is_relabelled_on_the_next_page_load_with_no_new_qa_run(world):
    container, client, repo = world
    agent_flag(container)
    # the same stored flag, before and after the repo's apps were set up: the page recomputes it from the cause
    assert "Open Settings &gt; Apps" in client.get("/sprints/ticket/ABC-1").text
    container.upsert_app({"name": "link", "root": "apps/link", "command": "pnpm --filter @loanpal/link run start --port {port}"})
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Open Settings &gt; Apps" not in page and "Add a bot account" in page  # apps are set up: the rest still apply


def test_the_commands_action_opens_settings_with_the_pattern_added_and_a_confirm(world):
    import html
    container, client, _ = world
    page = html.unescape(client.get("/settings", params={"commands_role": "qa", "commands_add": "pnpm --filter link exec tsc --noEmit"}).text)
    assert "pnpm --filter link exec tsc --noEmit</textarea>" in page and 'name="confirm" value="yes" required' in page
    assert "Allow QA to run" in page or "Allow qa to run" in page.lower()
    refused = client.post("/settings/commands", data={"role": "qa", "patterns": "pnpm --filter link exec tsc --noEmit",
                                                       "added": "pnpm --filter link exec tsc --noEmit"}, follow_redirects=False)
    assert "Not saved" in html.unescape(refused.headers["location"]) or "Not+saved" in refused.headers["location"] or "Not%20saved" in refused.headers["location"]
    assert not container.command_grants().get("qa")
    client.post("/settings/commands", data={"role": "qa", "patterns": "pnpm --filter link exec tsc --noEmit",
                                             "added": "pnpm --filter link exec tsc --noEmit", "confirm": "yes"}, follow_redirects=False)
    assert container.command_grants()["qa"]


def test_the_apps_page_opens_the_candidate_a_flag_points_at(world):
    _, client, _ = world
    page = client.get("/settings/apps", params={"candidate": "link"}).text
    assert 'id="set-up"' in page and "the changes point here" in page and 'id="sign-in"' in page
    assert "This repo has no app Pokepod can test" in page


def test_settings_and_the_ticket_page_say_apps_are_not_set_up(world):
    _, client, _ = world
    settings = client.get("/settings").text
    assert "Apps: not set up (3 found)" in settings and "Set up your apps" in settings
    ticket_page = client.get("/sprints/ticket/ABC-1").text
    assert 'id="apps-unset"' in ticket_page and "a guess could be the wrong app" in ticket_page


# --- a check on the wrong app is never a clean pass (A) ---

def stub_report(tmp_path):
    return {"v": 1, "id": "abc12345", "at": 1, "status": "ok", "message": "", "summary": "no new errors, no visual change",
            "base": {"ref": "main", "commit": "a" * 40}, "after": {"ref": "ABC-1", "commit": "b" * 40},
            "viewports": ["desktop"], "threshold": 0.01, "large": 10.0, "scale": 1, "targets": [], "errors": [], "logs": [],
            "dir": str(tmp_path)}


def test_a_browser_check_on_another_app_than_the_diffs_is_reported_as_that_and_blocks_approval(world, tmp_path):
    from pokepod.domain.execution import browser_report
    container, _, repo = world
    # the person once typed the idp app's command for the whole repo; the ticket changes apps/link
    container.set_project_commands(app_cmd="pnpm --filter @loanpal/refi-idp-web run dev --port {port}")
    g = gateway(container, repo)
    g._app.browser_check = lambda **kw: stub_report(tmp_path)
    g._toolbox.compare_base = lambda *a, **k: ("main", "a" * 40)
    g._toolbox.head = lambda: "b" * 40
    g._toolbox.uncommitted = lambda: False
    error, text = call(g, "browser_check", {"targets": ["/"]})
    out = json.loads(text)
    assert not error and out["wrong_app"] == {"tested": "refi-idp-web", "pointed": ["link"]}
    assert "tested refi-idp-web, but this ticket changes link" in out["summary"] and "not a pass" in out["summary"]
    assert "not_run" in out["next"] and "do not approve" in out["next"]
    with container.session() as s:
        notes = [browser_report.read_note(e.detail) for e in s.tickets.history("ABC-1") if e.kind == "browser_check"]
    [note] = [n for n in notes if n]
    assert note["status"] == "wrong_app" and "not a pass" in note["summary"]
    assert "not approving: browser check abc12345" in browser_report.refusal([note], [], required=True)


def test_a_check_on_the_right_app_is_unchanged(world, tmp_path):
    container, _, repo = world
    container.set_project_commands(app_cmd="pnpm --filter @loanpal/link run start --port {port}")
    g = gateway(container, repo)
    g._app.browser_check = lambda **kw: stub_report(tmp_path)
    g._toolbox.compare_base = lambda *a, **k: ("main", "a" * 40)
    g._toolbox.head = lambda: "b" * 40
    g._toolbox.uncommitted = lambda: False
    out = json.loads(call(g, "browser_check", {"targets": ["/"]})[1])
    assert "wrong_app" not in out and out["status"] == "ok"


# --- onboarding (C) ---

class Answers:
    """Typed answers, one per question, in order; running out is the terminal going away."""

    def __init__(self, *given):
        self.left = list(given)
        self.asked = []

    def __call__(self, prompt=""):
        self.asked.append(prompt)
        if not self.left:
            raise EOFError
        return self.left.pop(0)


def onboard(container, monkeypatch, *given, proven=True):
    from pokepod.entrypoints import cli
    typed = Answers(*given)
    monkeypatch.setattr("builtins.input", typed)
    monkeypatch.setattr(type(container), "prove_app", lambda self, command, url="", route="": (
        {"ok": True, "url": "http://127.0.0.1:1", "screenshot": "", "message": ""} if proven
        else {"ok": False, "url": "", "screenshot": "", "message": "boom: did not start"}))
    code = cli._set_up_apps(container, True)
    return code, typed


def pick(container, name):
    return str([a["name"] for a in container.apps_unset()].index(name) + 1)


def test_onboarding_does_not_finish_until_an_app_is_saved_or_it_is_skipped_or_there_is_no_testable_app(world, monkeypatch, capsys):
    container, _, _ = world
    code, typed = onboard(container, monkeypatch, "", "")  # nothing chosen, twice: it asks again, then skips out loud
    out = capsys.readouterr().out
    assert code == 0 and "This is not finished" in out and "Skipped for now" in out
    assert container.config().agents.apps_skipped is True and container.apps_unset()  # still not set up: checklist stays


def test_onboarding_saves_an_app_after_it_started_and_asks_sign_in_and_where_the_feature_lives_inline(world, monkeypatch, capsys):
    container, _, _ = world
    n = pick(container, "link")
    code, typed = onboard(container, monkeypatch, n, "/calculators", "y", "LINK_EMAIL", "LINK_PASSWORD", "cloud", "d")
    saved = [a for a in container.config().agents.apps if a["name"] == "link"]
    assert code == 0 and saved and saved[0]["route"] == "/calculators" and saved[0]["email_env"] == "LINK_EMAIL"
    assert saved[0]["password_env"] == "LINK_PASSWORD" and saved[0]["needs"] == ["cloud"] and saved[0]["root"] == "apps/link"
    assert any("sign in locally" in q for q in typed.asked) and any("Where in link" in q for q in typed.asked)
    assert container.apps_unset() == []  # configured now


def test_a_failed_app_saves_nothing_and_the_person_can_pick_another_or_say_no_testable_app(world, monkeypatch, capsys):
    container, _, _ = world
    code, typed = onboard(container, monkeypatch, pick(container, "link"), "", "n", proven=False)
    assert code == 0 and "boom: did not start" in capsys.readouterr().err
    assert container.config().agents.apps == [] and container.config().agents.app_cmd == "none"  # a saved choice
    assert container.apps_unset() == []


def test_linking_a_multi_app_repo_without_a_terminal_says_apps_are_not_set_up(world, capsys):
    from pokepod.entrypoints import cli
    container, _, _ = world
    assert cli._set_up_apps(container, False) == 0
    assert "Apps: not set up (3 found)" in capsys.readouterr().out and container.apps_unset()


def test_a_terminal_that_goes_away_mid_way_is_a_skip_said_out_loud(world, monkeypatch, capsys):
    container, _, _ = world
    code, _ = onboard(container, monkeypatch)  # no answers at all
    assert code == 0 and "No answer: skipped for now" in capsys.readouterr().out and container.config().agents.apps_skipped


# --- an install that already works (D) ---

def test_an_install_with_a_multi_app_repo_and_no_saved_apps_gets_exactly_one_notice_with_the_waiting_count(bare):
    container, _ = bare
    agent_flag(container)  # a ticket already waits on this
    assert container.announce_apps_setup() is True
    assert container.announce_apps_setup() is False and container.announce_apps_setup() is False
    notices = [n for n in container.notices().open_notices() if n["source"] == "apps"]
    assert len(notices) == 1 and notices[0]["href"] == "/settings/apps#set-up" and "1 ticket already waits on it" in notices[0]["message"]
    container.notices().acknowledge(notices[0]["id"])  # dismissed: not said again, but the checklist stays
    assert container.announce_apps_setup() is False and container.apps_unset()
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins), base_url="http://127.0.0.1")
    assert "Apps: not set up (3 found)" in client.get("/settings").text


def test_an_install_with_saved_apps_gets_no_notice(bare):
    container, _ = bare
    container.upsert_app({"name": "link", "root": "apps/link", "command": "pnpm --filter @loanpal/link run start --port {port}"})
    assert container.announce_apps_setup() is False
    assert [n for n in container.notices().open_notices() if n["source"] == "apps"] == []


def test_the_web_app_says_it_once_when_it_starts(bare):
    container, _ = bare
    again = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins), base_url="http://127.0.0.1")
    again.get("/settings")
    assert len([n for n in container.notices().open_notices() if n["source"] == "apps"]) == 1


def test_doctor_fails_for_the_unconfigured_multi_app_case_and_status_shows_it(world, capsys, monkeypatch):
    from pokepod.entrypoints import cli
    container, _, _ = world
    monkeypatch.setattr(cli, "_container", lambda args: container)
    monkeypatch.setattr(type(container.machine_checks), "run_checks", lambda self, **k: [], raising=False)
    monkeypatch.setattr(type(container.machine_checks), "format_checks", lambda self, checks: "", raising=False)
    code = cli.cmd_doctor(object())
    out = capsys.readouterr()
    assert code == 1 and "FAILED apps" in out.out and "/settings/apps#set-up" in out.out and "1 check(s) failed" in out.err
    agent_flag(container)
    class Args: db = None; config = None
    cli.cmd_status(Args())
    status = capsys.readouterr().out
    assert "apps: not set up (3 found" in status and "1 ticket waiting" in status


def test_doctor_does_not_fail_once_an_app_is_saved(world, capsys, monkeypatch):
    from pokepod.entrypoints import cli
    container, _, _ = world
    container.upsert_app({"name": "link", "root": "apps/link", "command": "pnpm --filter @loanpal/link run start --port {port}"})
    monkeypatch.setattr(cli, "_container", lambda args: container)
    monkeypatch.setattr(type(container.machine_checks), "run_checks", lambda self, **k: [], raising=False)
    monkeypatch.setattr(type(container.machine_checks), "format_checks", lambda self, checks: "", raising=False)
    monkeypatch.setattr(type(container), "check_saved_app", lambda self: None)
    assert "FAILED apps" not in (cli.cmd_doctor(object()), capsys.readouterr().out)[1]
