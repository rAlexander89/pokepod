"""The agents table, the seeds, the versions, and the task template. The engine runs this plugin's migrations, and
the table is created the same way the core's are."""

import sqlite3

import pytest

from pokepod.adapters.persistence.sqlite import migrations
from pokepod.adapters.persistence.sqlite.migrations import table_prefix
from pokepod_agents import IDENTITY, Plugin
from pokepod_agents.repository import AgentError, AgentRepository, render
from pokepod_agents.schema import PREFIX, SEEDS, STEPS, TABLE


@pytest.fixture
def db(tmp_path):
    """A database with this plugin's tables, made by the engine's runner, as an upgrade with the plugin enabled does."""
    path = tmp_path / "pokepod.sqlite"
    namespace = migrations.Namespace(IDENTITY, tuple(migrations.Step(v, n, f) for v, n, f in STEPS), plugin=True)
    conn = sqlite3.connect(str(path), isolation_level=None)
    migrations.apply(conn, [(namespace, s) for s in namespace.steps])
    yield conn
    conn.close()


def clock(t=1000.0):
    state = {"t": t}

    def now():
        state["t"] += 1
        return state["t"]
    return now


def test_the_prefix_is_the_engines_prefix_for_this_identity():
    assert PREFIX == table_prefix(IDENTITY) and TABLE.startswith(PREFIX)


def test_the_standard_agents_are_seeded_as_version_one(db):
    repo = AgentRepository(db)
    ids = [a.agent_id for a in repo.list_current()]
    assert ids == ["dev", "perf_review", "performance", "pr_review", "product", "qa", "staff", "triage"]
    dev = repo.current("dev")
    assert dev.version == 1 and dev.name == "Dev" and dev.role == "dev"
    assert dev.system_prompt.startswith("# Dev agent: system prompt")
    assert dev.updated_at == 0


def test_seeding_twice_changes_nothing(db):
    before = db.execute(f"select count(*) from {TABLE}").fetchone()
    seed = STEPS[1][2]
    seed(db)
    assert db.execute(f"select count(*) from {TABLE}").fetchone() == before


def test_an_edit_writes_a_new_version_and_keeps_the_old_one(db):
    repo = AgentRepository(db, clock=clock())
    repo.update("dev", personality="Careful, terse, writes tests first.")
    current = repo.current("dev")
    assert current.version == 2 and current.personality == "Careful, terse, writes tests first."
    assert current.updated_at > 0
    versions = repo.history("dev")
    assert [v.version for v in versions] == [2, 1]
    assert versions[1].personality == ""  # the first version is unchanged


def test_a_new_agent_starts_at_version_one_and_its_id_is_checked(db):
    repo = AgentRepository(db, clock=clock())
    made = repo.create("docs_writer", name="Docs", role="docs", system_prompt="Write docs.",
                       task_template="{{summary}}", tool_grants=("item.comment",))
    assert made.version == 1 and made.tool_grants == ("item.comment",)
    with pytest.raises(AgentError, match="already exists"):
        repo.create("docs_writer", name="x", role="x", system_prompt="x", task_template="x")
    with pytest.raises(AgentError, match="lowercase letters"):
        repo.create("Bad Name", name="x", role="x", system_prompt="x", task_template="x")


def test_an_empty_prompt_or_an_unknown_field_is_refused(db):
    repo = AgentRepository(db, clock=clock())
    with pytest.raises(AgentError, match="system prompt cannot be empty"):
        repo.update("dev", system_prompt="   ")
    with pytest.raises(AgentError, match="cannot be changed"):
        repo.update("dev", agent_id="other")
    with pytest.raises(AgentError, match="no agent called"):
        repo.update("nobody", name="x")


def test_the_task_template_is_filled_from_the_ticket_and_values_are_not_read_as_placeholders():
    out = render("Ticket {{key}}: {{summary}}\nNotes: {{missing}}", {"key": "ABC-1", "summary": "say {{key}}"})
    assert out == "Ticket ABC-1: say {{key}}\nNotes: "


def test_the_seed_folder_has_every_standard_prompt():
    import json
    for seed in json.loads((SEEDS.parent / "seeds.json").read_text()):
        assert (SEEDS / seed["file"]).exists(), seed["file"]
