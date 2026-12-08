"""QA can build the project with the commands a person set, and the PokeRun builds too (issue 71)."""
import sys
from pathlib import Path

import pytest

from pokepod.adapters.runner.toolbox import WorktreeToolbox
from pokepod.application.execution.gateway import RunTools
from pokepod.domain.board.events import last_build
from pokepod.domain.delivery import pokerun
from pokepod.domain.workspace.config import build_commands
from tests.builders import make_container, make_repo, payload, sync, ticket


def python(code):
    return f'{sys.executable} -c "{code}"'


def toolbox(repo, *commands):
    return WorktreeToolbox(worktree=repo, key="ABC-1", build_cmd=commands, install_cmd="none")


def test_with_no_build_command_nothing_runs(tmp_path):
    assert toolbox(make_repo(tmp_path / "r")).run_build() == {"configured": False,
                                                              "note": "no build command is set (Settings, Tests and app)"}


def test_commands_run_in_order_and_stop_at_the_first_failure(tmp_path):
    repo = make_repo(tmp_path / "r")
    mark = lambda letter: python(f"open('{tmp_path}/ran','a').write('{letter}')")
    assert toolbox(repo, mark("a"), mark("b")).run_build()["exit_code"] == 0
    assert (tmp_path / "ran").read_text() == "ab"
    failing = python("raise SystemExit(3)")
    ran = toolbox(repo, failing, mark("c")).run_build()
    assert (ran["exit_code"], ran["command"]) == (3, failing) and (tmp_path / "ran").read_text() == "ab"


def test_what_a_person_types_becomes_a_list():
    assert build_commands("pnpm build && dotnet build\n make") == ["pnpm build", "dotnet build", "make"]
    assert build_commands("") == [] and build_commands(["a", " "]) == ["a"]


def test_a_build_is_written_on_the_ticket_and_only_some_roles_may_ask(tmp_path):
    repo = make_repo(tmp_path / "repo")
    container = make_container(tmp_path, repo=repo)
    container.set_project_commands(build_cmd=python("pass"))
    assert container.settings().build_cmd == (python("pass"),) and container.project_commands()["build_cmd"] == python("pass")
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1")]))
        tools = lambda role: RunTools(role=role, key="ABC-1", commands=s.tickets, queries=s.queries,
                                      toolbox=toolbox(repo, python("pass")), app=None)
        assert tools("qa").run_build()["exit_code"] == 0
        with pytest.raises(PermissionError):
            tools("staff").run_build()
        assert last_build(s.tickets.history("ABC-1"))["ok"] is True


def test_the_pokerun_builds_between_installing_and_testing():
    checks = pokerun.default_checks("pnpm test", install_cmd="pnpm install --frozen-lockfile", build_cmd=("pnpm build",))
    assert [c["command"] for c in checks] == ["pnpm install --frozen-lockfile", "pnpm build", "pnpm test"]
    assert all(c["source"] == pokerun.CONFIGURED for c in checks)


def test_the_agent_cannot_choose_the_command_and_qa_is_told_to_decide():
    from pokepod.entrypoints.gateway import TOOLS
    from pokepod_claude_code.runner import PROFILES
    spec = next(t for t in TOOLS if t["name"] == "run_build")
    assert spec["inputSchema"] == {"type": "object", "properties": {}}
    allowed = {role for role, profile in PROFILES.items() if any(t.endswith("run_build") for t in profile["allowed_tools"])}
    assert allowed == {"qa", "dev", "perf_review"}
    root = Path(__file__).resolve().parents[2]
    for path in (root / "prompts/qa.md", root / "plugins/rAlexander89/agents/pokepod_agents/seeds/qa.md"):
        text = path.read_text()
        assert "Does it need a build?" in text and "say why in one line" in text
