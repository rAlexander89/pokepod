"""The agents' instructions as the runs read them: the current version, with the personality added."""

import sqlite3

import pytest

from wf import plugin_api as api
from wf.adapters.persistence.sqlite import migrations
from wf_agents import IDENTITY, Plugin, _Definitions
from wf_agents.repository import AgentRepository
from wf_agents.schema import STEPS


class Host:
    def __init__(self, path):
        self._path = path

    def store(self):
        return sqlite3.connect(str(self._path), isolation_level=None)


@pytest.fixture
def host(tmp_path):
    path = tmp_path / "wf.sqlite"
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
