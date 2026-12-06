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
