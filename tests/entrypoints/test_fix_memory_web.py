"""Fix memory in the app: a record is made when a person resolves a flag, the card says "seen before", the Memory page
manages the records, and nothing leaves the machine."""
import dataclasses
import html
import json
import re
from pathlib import Path

import pytest

from pokepod.adapters.config import changes as config_changes
from pokepod.adapters.config import workspace as cfgmod
from tests.entrypoints.test_flag_cards import build, flag, panel

ROOT = Path(__file__).resolve().parents[2]
APP = dict(kind="stuck", summary="The app command is asking a question.", ask="Set the app command and URL for this repo",
           detail="sst dev prompts for a stage name", who_fixes="repo")


def rows(container):
    with container.session() as s:
        return s.fix_memory().listing()


def answer(client, text="Use pnpm --filter link start", follow=False):
    return client.post("/sprints/ticket/ABC-1/answer", data={"answer": text}, follow_redirects=follow)


def test_answering_a_flag_saves_what_was_done_and_says_it_will_check_whether_it_worked(tmp_path):
    container, client = build(tmp_path)
    flag(container, **APP)
    page = html.unescape(answer(client, follow=True).text)
    assert "Saved. I will check whether it worked." in page
    [r] = rows(container)
    assert r["how"] == "answered" and r["text"] == "Use pnpm --filter link start" and r["verdict"] == "unknown"
    assert r["summary"] == APP["summary"] and r["kind"] == "stuck" and r["role"] == "pr_review"


def test_clearing_a_flag_without_an_answer_is_a_record_too(tmp_path):
    container, client = build(tmp_path)
    flag(container, **APP)
    client.post("/sprints/ticket/ABC-1/flag/clear")
    assert [r["how"] for r in rows(container)] == ["cleared"]


def test_a_setting_changed_while_the_flag_was_open_is_captured_and_a_secret_is_not(tmp_path):
    container, client = build(tmp_path)
    flag(container, **APP)
    container.set_project_commands(app_cmd="pnpm --filter link start")
    cfg = container.config()
    cfg.model = dataclasses.replace(cfg.model, api_key_env="MY_VERY_SECRET_VARIABLE")
    container.save_config(cfg)
    answer(client, "Set the app command")
    [r] = rows(container)
    assert r["how"] == "setting"
    changed = {c["key"]: c for c in r["settings"]}
    assert changed["agents.app_cmd"]["new"] == "pnpm --filter link start" and changed["agents.app_cmd"]["old"] == ""
    assert changed["model.api_key_env"]["new"] == "<hidden>"
    assert "MY_VERY_SECRET_VARIABLE" not in json.dumps(r) and "MY_VERY_SECRET_VARIABLE" not in config_changes.path_for(container.config_path).read_text()


def test_the_next_similar_flag_says_seen_before_with_what_fixed_it(tmp_path):
    container, client = build(tmp_path)
    flag(container, **APP)
    answer(client)
    flag(container, **{**APP, "summary": "The app command is asking a question again.", "detail": "sst dev prompts again"})
    card = html.unescape(panel(client))
    assert 'id="seen-before"' in card and "Seen before:" in card and "1 similar flag." in card
    assert "What fixed it:" in card and "Use pnpm --filter link start" in card and "worked 0 of 1" in card


def test_a_settings_fix_can_be_applied_only_after_the_box_is_ticked(tmp_path):
    container, client = build(tmp_path)
    flag(container, **APP)
    container.set_project_commands(app_cmd="pnpm --filter link start")
    answer(client, "Set it")
    container.set_project_commands(app_cmd="sst dev")  # something changed it back
    flag(container, **{**APP, "summary": "The app command is asking a question once more."})
    card = html.unescape(panel(client))
    assert "/settings/memory/apply" in card and "agents.app_cmd" in card
    record_id = rows(container)[0]["id"]
    client.post("/settings/memory/apply", data={"record": record_id, "back": "/sprints/ticket/ABC-1"}, follow_redirects=False)
    assert container.config().agents.app_cmd == "sst dev"  # no confirm: nothing changed
    sent = client.post("/settings/memory/apply", data={"record": record_id, "confirm": "yes", "back": "/sprints/ticket/ABC-1"},
                       follow_redirects=False)
    assert container.config().agents.app_cmd == "pnpm --filter link start" and sent.headers["location"].startswith("/sprints/ticket/ABC-1")


def test_a_permission_or_a_secret_in_a_fix_is_never_offered_as_apply(tmp_path):
    from pokepod.domain.board import fix_memory as rules
    r = {"settings": [{"key": "agents.app_cmd", "old": "a", "new": "b"}, {"key": "agents.max_concurrent_runs", "old": "1", "new": "9"},
                      {"key": "model.api_key_env", "old": "<hidden>", "new": "<hidden>"}]}
    assert [c["key"] for c in rules.applicable(r)] == ["agents.app_cmd"]


def test_with_memory_off_nothing_is_saved(tmp_path):
    container, client = build(tmp_path)
    client.post("/settings/memory/save", data={"embedder": "builtin", "rescore_runs": "2", "stale_days": "90", "max_records": "5000"})
    assert container.config().memory.enabled is False
    flag(container, **APP)
    page = html.unescape(answer(client, follow=True).text)
    assert rows(container) == [] and "I will check whether it worked" not in page


def test_a_remote_embedder_needs_an_address_and_a_yes(tmp_path):
    container, client = build(tmp_path)
    base = {"enabled": "yes", "rescore_runs": "2", "stale_days": "90", "max_records": "5000"}
    page = html.unescape(client.post("/settings/memory/save", data={**base, "embedder": "remote", "remote_endpoint": "https://e.test/x"},
                                     follow_redirects=True).text)
    assert "Not saved" in page and container.config().memory.embedder == "builtin"
    client.post("/settings/memory/save", data={**base, "embedder": "remote", "remote_endpoint": "https://e.test/x", "confirm_remote": "yes"})
    assert container.config().memory.embedder == "remote" and container.config().memory.remote_endpoint == "https://e.test/x"
    page = html.unescape(client.get("/settings/memory").text)
    assert "remote (https://e.test/x)" not in page or "leaves this machine" in page


def test_the_memory_page_lists_searches_opens_edits_hides_and_deletes(tmp_path):
    container, client = build(tmp_path)
    flag(container, **APP)
    answer(client)
    page = html.unescape(client.get("/settings/memory").text)
    assert "stay on this machine" in page and APP["summary"] in page and "built-in" in page and "1</b><span" in page
    assert APP["summary"] in html.unescape(client.get("/settings/memory", params={"q": "app command question"}).text)
    assert "No record matches." in client.get("/settings/memory", params={"q": "zebra marmalade quantum"}).text
    rid = rows(container)[0]["id"]
    shown = html.unescape(client.get("/settings/memory", params={"open": rid}).text)
    assert "What was done:" in shown and "Use pnpm --filter link start" in shown and "worked 0 of 1" in shown
    client.post(f"/settings/memory/record/{rid}/edit", data={"summary": "The stage prompt blocks the app"})
    assert rows(container)[0]["summary"] == "The stage prompt blocks the app"
    client.post(f"/settings/memory/record/{rid}/suggest", data={"on": "no"})
    assert rows(container)[0]["no_suggest"] is True
    flag(container, **{**APP, "summary": "The stage prompt blocks the app again."})
    assert 'id="seen-before"' not in panel(client)  # do not suggest: the card stays quiet
    exported = client.get("/settings/memory/export.json")
    assert exported.headers["content-type"].startswith("application/json") and json.loads(exported.text)[0]["id"] == rid
    client.post(f"/settings/memory/record/{rid}/delete")
    assert rows(container) == []
    with container.session() as s:
        assert s.conn.execute("select count(*) from fix_memory").fetchone()[0] == 0  # the vector went with the row


def test_delete_all_needs_the_box_and_clears_the_settings_log_too(tmp_path):
    container, client = build(tmp_path)
    flag(container, **APP)
    container.set_project_commands(app_cmd="x")
    answer(client)
    client.post("/settings/memory/delete-all", data={})
    assert len(rows(container)) == 1
    client.post("/settings/memory/delete-all", data={"confirm": "yes"})
    assert rows(container) == [] and not config_changes.path_for(container.config_path).exists()


def test_the_memory_page_is_linked_from_settings(tmp_path):
    _, client = build(tmp_path)
    assert 'href="/settings/memory"' in client.get("/settings").text


def test_nothing_in_fix_memory_is_part_of_telemetry_or_shared_evals():
    """No module that sends anything, or builds what is sent, mentions fix memory."""
    for p in (ROOT / "src/pokepod").rglob("*.py"):
        if re.search(r"telemetry|share|usage|prediction", p.name):
            assert "fix_memory" not in p.read_text(), p
    sent = (ROOT / "src/pokepod/application/execution/eval_share.py").read_text()
    assert "memory" not in sent


def test_re_running_the_agent_over_a_flag_is_a_record_and_a_re_run_with_no_flag_is_not(tmp_path):
    from pokepod.entrypoints.web.viewmodels import rerun
    container, client = build(tmp_path)
    with container.session() as s:
        rerun.remember(s, "ABC-1", "Use the staging stage", ["pnpm test"])
    assert rows(container) == []  # nothing was flagged
    flag(container, **APP)
    with container.session() as s:
        rerun.remember(s, "ABC-1", "Use the staging stage", ["pnpm test"])
    [r] = rows(container)
    assert r["how"] == "reran" and "Use the staging stage" in r["text"] and "allowed once: pnpm test" in r["text"]
    assert r["summary"] == APP["summary"]
