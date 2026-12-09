"""Finding, trying and saving the command that starts the app (issue 89): the ranked list, prove-before-save, the skip choice."""
import html
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from pokepod.entrypoints import cli
from pokepod.entrypoints.web.app import create_app
from tests.builders import make_container, make_repo
from tests.entrypoints.test_needs_you import flagged

OK = {"ok": True, "url": "http://127.0.0.1:5000", "command": "", "message": "answered", "tail": "", "screenshot": "",
      "state": "answered"}
BAD = {"ok": False, "url": "http://127.0.0.1:5000", "command": "", "state": "exited", "screenshot": "", "tail": "",
       "message": "the app did not start: `sst dev` exited with code 1 after asking for input\nStage name: "}


def sst_repo(tmp_path):
    repo = make_repo(tmp_path / "repo")
    (repo / "package.json").write_text(json.dumps({"name": "rcc", "scripts": {"start": "pnpm build && sst dev"}}))
    (repo / "pnpm-lock.yaml").write_text("")
    (repo / "apps" / "link").mkdir(parents=True)
    (repo / "apps" / "link" / "package.json").write_text(json.dumps(
        {"name": "link", "scripts": {"start": "astro dev", "dev": "sst bind astro dev --stage dev"}}))
    return repo


def prover(monkeypatch, answers):
    """A stand-in for starting the app: returns the next answer and notes what it was asked."""
    asked = []

    def prove(command, **kw):
        asked.append((command, kw.get("url", "")))
        return {**(answers.pop(0) if isinstance(answers, list) else answers), "command": command}
    monkeypatch.setattr("pokepod.bootstrap.prove_app_command", prove)
    return asked


def test_the_choices_put_the_plain_server_first_and_say_why_sst_ranks_lower(tmp_path):
    container = make_container(tmp_path, repo=sst_repo(tmp_path))
    found = container.app_choices()["candidates"]
    assert found[0]["command"].startswith("pnpm --filter link run start") and not found[0]["concerns"]
    lower = next(c for c in found if c["command"] == "pnpm run start")
    assert "stage name" in lower["note"] and found.index(lower) > 0
    # what runs with nothing saved is never the one that needs credentials
    assert container.settings().app_cmd.startswith("pnpm --filter link run start")


def test_a_repo_with_only_an_sst_script_gets_no_silent_guess(tmp_path):
    repo = make_repo(tmp_path / "repo")
    (repo / "package.json").write_text(json.dumps({"scripts": {"start": "sst dev"}}))
    container = make_container(tmp_path, repo=repo)
    assert container.settings().app_cmd == "" and container.app_choices()["candidates"][0]["concerns"]


def test_a_command_is_saved_only_after_the_app_answered(tmp_path, monkeypatch):
    container = make_container(tmp_path, repo=sst_repo(tmp_path))
    prover(monkeypatch, [BAD, OK])
    with pytest.raises(ValueError):  # never tried
        container.save_app("astro dev --port {port}")
    assert not container.prove_app("pnpm run start")["ok"]
    with pytest.raises(ValueError):  # it failed, so there is nothing to save
        container.save_app("pnpm run start")
    assert container.config().agents.app_cmd == ""
    assert container.prove_app("pnpm --filter link run start")["ok"]
    container.save_app("pnpm --filter link run start")
    assert container.config().agents.app_cmd == "pnpm --filter link run start"
    with pytest.raises(ValueError):  # one proof, one save
        container.save_app("pnpm --filter link run start")


def test_skipping_turns_browser_checks_off_and_qa_has_no_app_to_require(tmp_path):
    container = make_container(tmp_path, repo=sst_repo(tmp_path))
    container.skip_browser_checks()
    assert container.browser_checks_off() and container.settings().app_cmd == "" and container.config().agents.app_cmd == "none"


def test_the_ticket_page_says_browser_checks_are_off(tmp_path):
    container, client = flagged(tmp_path)
    assert 'id="browser-off"' not in client.get("/sprints/ticket/ABC-1").text
    container.skip_browser_checks()
    page = client.get("/sprints/ticket/ABC-1").text
    assert 'id="browser-off"' in page and "Browser checks are off for this repo" in page


def web(tmp_path):
    container = make_container(tmp_path, repo=sst_repo(tmp_path))
    return container, TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins),
                                 base_url="http://127.0.0.1")


def test_the_page_lists_the_commands_with_why_and_a_try_button(tmp_path):
    _, client = web(tmp_path)
    page = html.unescape(client.get("/settings/app").text)
    assert "pnpm --filter link run start" in page and "Needs care:" in page and "stage name" in page and "Try it" in page
    assert "turn browser checks off" in page


def test_trying_shows_the_result_and_saves_nothing_until_the_person_says_yes(tmp_path, monkeypatch):
    container, client = web(tmp_path)
    prover(monkeypatch, [OK])
    page = client.post("/settings/app/try", data={"command": "pnpm --filter link run start"}).text
    assert "The app answered at http://127.0.0.1:5000" in page and "Is this your app?" in page
    assert container.config().agents.app_cmd == ""
    saved = client.post("/settings/app/save", data={"command": "pnpm --filter link run start"}, follow_redirects=False)
    assert saved.status_code == 303 and container.config().agents.app_cmd == "pnpm --filter link run start"


def test_a_save_without_a_successful_try_is_refused(tmp_path):
    container, client = web(tmp_path)
    page = client.post("/settings/app/save", data={"command": "rm -rf /"}).text
    assert "saved only after the app answered" in page and container.config().agents.app_cmd == ""


def test_a_failed_try_shows_the_output_and_saves_nothing(tmp_path, monkeypatch):
    container, client = web(tmp_path)
    prover(monkeypatch, [BAD])
    page = html.unescape(client.post("/settings/app/try", data={"command": "pnpm run start"}).text)
    assert "The app did not start" in page and "Stage name:" in page and "Nothing was saved" in page
    assert "Yes, save this command" not in page and container.config().agents.app_cmd == ""


def test_settings_try_it_uses_the_typed_command_or_the_guess(tmp_path, monkeypatch):
    _, client = web(tmp_path)
    asked = prover(monkeypatch, OK)
    client.post("/settings/app/try", data={"app_cmd": "make go", "app_url": "http://127.0.0.1:3002"})
    client.post("/settings/app/try", data={"app_cmd": ""})
    assert asked[0] == ("make go", "http://127.0.0.1:3002") and asked[1][0].startswith("pnpm --filter link run start")


def test_skip_from_the_page_is_remembered(tmp_path):
    container, client = web(tmp_path)
    assert client.post("/settings/app/skip", follow_redirects=False).status_code == 303
    assert container.browser_checks_off()
    assert "Browser checks are off for this repo" in client.get("/settings/app").text


def args(container, sub, monkeypatch):
    monkeypatch.setattr(cli, "_container", lambda _: container)  # the container the test built, already migrated
    return SimpleNamespace(app_cmd=sub)


def test_doctor_reports_a_saved_command_that_no_longer_starts(tmp_path, monkeypatch, capsys):
    container = make_container(tmp_path, repo=sst_repo(tmp_path))
    container.set_project_commands(app_cmd="pnpm run start")
    prover(monkeypatch, BAD)
    assert cli.cmd_app(args(container, "check", monkeypatch)) == 1
    assert "FAILED" in capsys.readouterr().err
    prover(monkeypatch, OK)
    assert cli.cmd_app(args(container, "check", monkeypatch)) == 0
    container.skip_browser_checks()
    assert cli.cmd_app(args(container, "check", monkeypatch)) == 0 and "no app command" in capsys.readouterr().out


def test_find_in_a_terminal_saves_only_after_a_yes_and_offers_the_next_after_a_failure(tmp_path, monkeypatch, capsys):
    container = make_container(tmp_path, repo=sst_repo(tmp_path))
    asked = prover(monkeypatch, [BAD, OK])
    answers = iter(["2", "1", "y"])  # a failing one, then the best, then yes
    monkeypatch.setattr(cli, "_ask", lambda *a, **k: next(answers))
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    assert cli.cmd_app(args(container, "find", monkeypatch)) == 0
    assert len(asked) == 2 and container.config().agents.app_cmd == asked[1][0]
    assert "did not start" in capsys.readouterr().err


def test_find_with_a_no_keeps_what_was_there_and_s_skips(tmp_path, monkeypatch):
    container = make_container(tmp_path, repo=sst_repo(tmp_path))
    prover(monkeypatch, OK)
    answers = iter(["1", "n", "s"])
    monkeypatch.setattr(cli, "_ask", lambda *a, **k: next(answers))
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    assert cli.cmd_app(args(container, "find", monkeypatch)) == 0
    assert container.config().agents.app_cmd == "none"


def test_without_a_terminal_find_only_lists(tmp_path, monkeypatch, capsys):
    container = make_container(tmp_path, repo=sst_repo(tmp_path))
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: False))
    assert cli.cmd_app(args(container, "find", monkeypatch)) == 0
    out = capsys.readouterr().out
    assert "pnpm --filter link run start" in out and "!" in out and container.config().agents.app_cmd == ""


# --- the flag card: the way an existing install gets out of "the app will not start" ---------------

from pokepod.domain.board import flag_card
from tests.builders import payload, set_stage, sync, ticket


def card_client(tmp_path):
    """A ticket QA flagged with "set the app command", over a repo whose root script is `sst dev`."""
    container = make_container(tmp_path, repo=sst_repo(tmp_path))
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1")]))
        set_stage(s.conn, "ABC-1", "ready_for_qa")
        card = flag_card.make("stuck", "The app asked a question.", "Set the app command and URL for this repo",
                              detail="Stage name: ", who_fixes="repo", action="set_app")
        s.tickets.set_flag("ABC-1", "needs-human", "qa", card["summary"])
        s.tickets.record_note("ABC-1", "qa", flag_card.NOTE, flag_card.encode(card))
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins),
                        base_url="http://127.0.0.1")
    return container, client


def flags(container):
    with container.session() as s:
        return list(s.tickets.get("ABC-1").flags)


def test_the_card_lists_the_candidates_each_with_a_try_and_save_button(tmp_path):
    _, client = card_client(tmp_path)
    page = html.unescape(client.get("/sprints/ticket/ABC-1").text)
    panel = page.split('id="app-commands"')[1].split("</section>")[0]
    assert panel.count("Try it and save") >= 3 and "pnpm --filter link run start" in panel
    assert "Needs care:" in panel and "stage name" in panel and "skip browser checks" in panel
    assert panel.index("pnpm --filter link run start") < panel.index("pnpm run start")  # the plain one first


def test_a_try_that_fails_keeps_the_flag_and_the_other_candidates_and_shows_the_output(tmp_path, monkeypatch):
    container, client = card_client(tmp_path)
    prover(monkeypatch, [BAD])
    client.post("/sprints/ticket/ABC-1/app", data={"command": "pnpm run start"}, follow_redirects=False)
    assert flags(container) == ["needs-human"] and container.config().agents.app_cmd == ""
    page = html.unescape(client.get("/sprints/ticket/ABC-1").text)
    panel = page.split('id="app-commands"')[1].split("</section>")[0]
    assert "It did not start the app" in panel and "Stage name:" in panel
    assert "pnpm --filter link run start" in panel  # the others are still offered


def test_a_try_that_works_saves_the_command_clears_the_flag_and_tells_the_next_run(tmp_path, monkeypatch):
    container, client = card_client(tmp_path)
    prover(monkeypatch, [OK])
    client.post("/sprints/ticket/ABC-1/app", data={"command": "pnpm --filter link run start"}, follow_redirects=False)
    assert container.config().agents.app_cmd == "pnpm --filter link run start" and flags(container) == []
    assert "Saved: agents start the app with" in html.unescape(client.get("/sprints/ticket/ABC-1").text)  # the next run reads it


def test_skip_from_the_card_saves_the_choice_and_clears_the_flag(tmp_path):
    container, client = card_client(tmp_path)
    client.post("/sprints/ticket/ABC-1/app", data={"skip": "yes"}, follow_redirects=False)
    assert container.browser_checks_off() and flags(container) == []
    assert 'id="browser-off"' in client.get("/sprints/ticket/ABC-1").text


def test_an_empty_try_does_nothing(tmp_path):
    container, client = card_client(tmp_path)
    client.post("/sprints/ticket/ABC-1/app", data={"command": "  "}, follow_redirects=False)
    assert flags(container) == ["needs-human"] and container.config().agents.app_cmd == ""


def test_with_no_command_saved_the_run_time_guess_skips_what_needs_credentials(tmp_path):
    from pokepod import bootstrap
    container = make_container(tmp_path, repo=sst_repo(tmp_path))
    assert bootstrap._app_command(container.config()).startswith("pnpm --filter link run start")
    root_only = make_repo(tmp_path / "other")
    (root_only / "package.json").write_text(json.dumps({"scripts": {"dev": "cdk watch", "start": "sst dev"}}))
    (tmp_path / "x").mkdir()
    (tmp_path / "y").mkdir()
    assert bootstrap._app_command(make_container(tmp_path / "x", repo=root_only).config()) == ""
    typed = make_container(tmp_path / "y", repo=root_only, app_cmd="make go")
    assert bootstrap._app_command(typed.config()) == "make go"  # what a person typed always wins
