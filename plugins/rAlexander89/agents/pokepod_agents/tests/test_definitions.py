"""The agents' instructions as the runs read them: the current version, with the personality added."""

import sqlite3

import pytest

from pokepod import plugin_api as api
from pokepod.adapters.persistence.sqlite import migrations
from pokepod_agents import IDENTITY, Plugin, _Definitions
from pokepod_agents.repository import AgentRepository
from pokepod_agents.schema import STEPS


class Host:
    def __init__(self, path):
        self._path = path

    def store(self):
        return sqlite3.connect(str(self._path), isolation_level=None)


@pytest.fixture
def host(tmp_path):
    path = tmp_path / "pokepod.sqlite"
    ns = migrations.Namespace(IDENTITY, tuple(migrations.Step(v, n, f) for v, n, f in STEPS), plugin=True)
    conn = sqlite3.connect(str(path), isolation_level=None)
    migrations.apply(conn, [(ns, s) for s in ns.steps])
    conn.close()
    return Host(path)


def test_the_seeded_prompt_is_the_runs_system_prompt(host):
    text = _Definitions(host).system_prompt("dev")
    assert text.startswith("# Dev agent: system prompt")


def test_a_personality_is_added_after_the_system_prompt(host):
    conn = host.store()
    AgentRepository(conn).update("dev", personality="Terse. Writes tests first.")
    conn.close()
    text = _Definitions(host).system_prompt("dev")
    assert text.endswith("## Your personality\nTerse. Writes tests first.\n")
    assert "# Dev agent: system prompt" in text


def test_an_edit_changes_what_the_next_run_reads(host):
    conn = host.store()
    AgentRepository(conn).update("qa", system_prompt="Test the app against the ticket.")
    conn.close()
    assert _Definitions(host).system_prompt("qa") == "Test the app against the ticket."


def test_an_unknown_agent_is_a_contract_error(host):
    with pytest.raises(api.ContractError, match="no agent called"):
        _Definitions(host).system_prompt("nobody")


def test_the_seeded_agents_have_no_grants_until_they_are_set(host):
    assert _Definitions(host).tool_grants("dev") == ()


def test_the_grants_are_the_current_versions(host):
    conn = host.store()
    repo = AgentRepository(conn)
    repo.update("qa", tool_grants=("get_ticket", "fetch_local"))
    repo.update("qa", tool_grants=("get_ticket", "approve_ticket"))
    conn.close()
    assert _Definitions(host).tool_grants("qa") == ("get_ticket", "approve_ticket")
    assert isinstance(_Definitions(host).tool_grants("qa"), tuple)


def test_an_unknown_agent_has_no_grants_and_says_so(host):
    with pytest.raises(api.ContractError, match="no agent called"):
        _Definitions(host).tool_grants("nobody")


def test_the_runs_read_the_current_versions_skills(host):
    defs = _Definitions(host)
    assert defs.skills("pr_review") == ()
    conn = host.store()
    AgentRepository(conn).update("pr_review", skills=("pr-review",))
    conn.close()
    assert defs.skills("pr_review") == ("pr-review",)
    with pytest.raises(api.ContractError):
        defs.skills("nobody")
