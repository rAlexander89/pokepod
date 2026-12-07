"""The agents pages through the web app: they render, a save makes a new version, and a bad save says why."""

import pytest
from fastapi.testclient import TestClient

from tests.builders import migrated  # noqa: F401  (the database helper the core's tests use)
from pokepod.adapters.config import workspace as cfgio
from pokepod.adapters.persistence.sqlite.schema import upgrade
from pokepod.application.plugins.loader import load
from pokepod.bootstrap import plugin_namespaces
from pokepod.domain.workspace.config import Config
from pokepod.entrypoints.web.app import create_app
from pokepod_agents import IDENTITY, Plugin
from pokepod_agents.repository import AgentRepository


@pytest.fixture
def client(tmp_path):
    report = load([(IDENTITY, Plugin())], enabled=[IDENTITY])
    db = tmp_path / "pokepod.sqlite"
    upgrade(db, extra=plugin_namespaces(report))
    cfg = tmp_path / "workflow.json"
    cfgio.save(Config(), cfg)
    return TestClient(create_app(config_path=cfg, db_path=db, plugins=report)), db


def test_the_list_shows_the_standard_agents_and_a_tab(client):
    c, _ = client
    page = c.get("/agents-admin").text
    assert "Agents" in page and "Dev" in page and "Performance review" in page
    assert "/agents-admin/dev" in page


def test_the_edit_page_shows_the_agent_and_its_versions(client):
    c, _ = client
    page = c.get("/agents-admin/dev").text
    assert "version 1" in page and "Task template" in page
    assert c.get("/agents-admin/nobody").status_code == 404


def test_saving_writes_a_new_version_and_the_page_shows_it(client):
    c, db = client
    r = c.post("/agents-admin/dev", data={"name": "Dev", "role": "dev", "system_prompt": "Write small changes.",
                                          "personality": "Calm.", "task_template": "{{key}}: {{summary}}",
                                          "model": "", "tool_grants": "item.comment, item.link", "bot_email": ""},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/agents-admin/dev"
    current = AgentRepository(_conn(db)).current("dev")
    assert current.version == 2 and current.tool_grants == ("item.comment", "item.link")
    assert "version 2" in c.get("/agents-admin/dev").text


def test_a_save_with_an_empty_prompt_says_why_and_writes_nothing(client):
    c, db = client
    r = c.post("/agents-admin/dev", data={"name": "Dev", "role": "dev", "system_prompt": "   ",
                                          "task_template": "x"})
    assert r.status_code == 400 and "system prompt cannot be empty" in r.text
    assert AgentRepository(_conn(db)).current("dev").version == 1


def test_a_new_agent_is_created_and_its_id_is_checked(client):
    c, db = client
    ok = c.post("/agents-admin/create", data={"agent_id": "docs_writer", "name": "Docs", "role": "docs",
                                              "system_prompt": "Write docs.", "task_template": "{{summary}}"},
                follow_redirects=False)
    assert ok.status_code == 303
    assert AgentRepository(_conn(db)).current("docs_writer").name == "Docs"
    bad = c.post("/agents-admin/create", data={"agent_id": "Bad Id", "name": "x", "role": "x",
                                               "system_prompt": "x", "task_template": "x"})
    assert bad.status_code == 400 and "lowercase letters" in bad.text


def _conn(db):
    import sqlite3
    return sqlite3.connect(str(db), isolation_level=None)


# --- the skills picker --------------------------------------------------------------------------------------------

def _home(tmp_path, monkeypatch, *names):
    for n in names:
        (tmp_path / "ch" / ".claude" / "skills" / n).mkdir(parents=True, exist_ok=True)
        (tmp_path / "ch" / ".claude" / "skills" / n / "SKILL.md").write_text(f"---\nname: {n}\ndescription: does {n}\n---\n")
    monkeypatch.setenv("HOME", str(tmp_path / "ch"))


def _form(c, **extra):
    base = {"name": "PR review", "role": "pr_review", "system_prompt": "s", "task_template": "t"}
    return {**base, **extra}


def test_the_picker_lists_the_skills_found_and_says_their_contents_go_to_claude(client, tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, "pr-review", "team-style")
    c, _ = client
    page = c.get("/agents-admin/pr_review").text
    assert 'value="pr-review"' in page and "does team-style" in page
    assert "sent" in page and "to Claude when this agent uses one" in page


def test_choosing_skills_saves_a_version_the_history_shows_and_the_page_remembers(client, tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, "pr-review", "team-style")
    c, db = client
    r = c.post("/agents-admin/pr_review", data={**_form(c), "skills": ["pr-review", "team-style"]}, follow_redirects=False)
    assert r.status_code == 303
    page = c.get("/agents-admin/pr_review").text
    assert 'value="pr-review" checked' in page and 'value="team-style" checked' in page
    assert "pr-review, team-style" in page and ">none<" in page  # version 2 lists them, version 1 listed none


def test_a_skill_typed_by_name_is_saved(client, tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    c, db = client
    c.post("/agents-admin/dev", data={**_form(c), "skills_extra": "team-review, other"}, follow_redirects=False)
    import sqlite3
    assert AgentRepository(sqlite3.connect(str(db))).current("dev").skills == ("team-review", "other")


def test_a_saved_skill_that_is_no_longer_found_shows_a_warning_and_stays_checked(client, tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, "kept")
    c, _ = client
    c.post("/agents-admin/dev", data={**_form(c), "skills": ["kept", "vanished"]}, follow_redirects=False)
    page = c.get("/agents-admin/dev").text
    assert 'value="vanished" checked' in page and "Not found in ~/.claude/skills" in page
    assert page.count("Not found in ~/.claude/skills") == 1  # only the one that is missing


def test_an_unchecked_picker_saves_no_skills_and_a_bad_name_says_why(client, tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, "pr-review")
    c, _ = client
    c.post("/agents-admin/dev", data={**_form(c), "skills": ["pr-review"]}, follow_redirects=False)
    c.post("/agents-admin/dev", data=_form(c), follow_redirects=False)
    assert 'value="pr-review" checked' not in c.get("/agents-admin/dev").text
    r = c.post("/agents-admin/dev", data={**_form(c), "skills_extra": "two words"})
    assert r.status_code == 400 and "not a skill name" in r.text
