"""Running an agent: the briefing and environment rules, and the service with fake runner and workspace."""
from pathlib import Path

import pytest

from tests.fakes import MemoryAgentRuns, MemoryBoardState, MemoryBoardUnitOfWork
from pokepod.application.board.tickets import TicketCommands
from pokepod.bootstrap import build_event_bus
from pokepod.application.execution.agent import AgentRunService
from pokepod.domain.board.errors import BoardError
from pokepod.domain.execution import agent_run
from pokepod.domain.execution.agent_run import RunResult


def detail(stage="in_dev", comments=()):
    return {"ticket": {"key": "K-1", "summary": "add search", "jira_status": "In Dev", "stage": stage,
                       "description": "make it", "acceptance": "it works"}, "comments": list(comments)}


def test_the_brief_has_the_ticket_notes_for_the_stage_and_the_whole_short_thread():
    comments = [{"author": f"a{i}", "body": f"c{i}"} for i in range(12)] + [{"author": "z", "body": ""}]
    text = agent_run.brief(detail("in_refinement", comments))
    assert text.startswith("Ticket K-1: add search\nStatus in Jira: In Dev. Internal stage: in_refinement.")
    assert "This is refinement." in text and "Acceptance criteria:\nit works" in text
    assert agent_run.REVIEW_NOTE in agent_run.brief(detail("pr_open"))
    assert "- a2 (unknown, undated): c2" in text and "- a1 (unknown, undated): c1" in text and "z (" not in text  # empty ones are dropped
    assert "left out" not in text
    assert "(none)" in agent_run.brief({"ticket": {**detail()["ticket"], "description": None}})


def test_the_system_prompt_gains_the_bot_account_only_when_there_is_one():
    assert agent_run.compose_system_prompt("base") == "base"
    text = agent_run.compose_system_prompt("base\n", "qa@bots.test", "/creds")
    assert text.startswith("base\n\n## Your app account") and "qa@bots.test" in text and "/creds" in text


def env(**kw):
    base = dict(role="qa", key="K-1", db_path="/db", worktree=Path("/wt"), test_cmd="t", app_cmd="a",
                app_url="http://x", bot_email="", credentials_path="", regression_url="", on_dev=False)
    return agent_run.gateway_env(**{**base, **kw})


def test_the_gateway_environment_carries_the_scope_and_the_secret_goes_to_the_dev_host_only():
    e = env()
    assert e["POKEPOD_ROLE"] == "qa" and e["POKEPOD_DB"] == "/db" and e["POKEPOD_WORKTREE"] == "/wt"
    assert "POKEPOD_RUNNER_SECRET" not in e and "POKEPOD_BOT_APP" not in e
    assert "POKEPOD_RUNNER_SECRET" not in env(runner_secret="s")  # no regression url: nothing to send it to
    e = env(runner_secret="s", regression_url="https://dev.example.test/app", on_dev=True)
    assert e["POKEPOD_RUNNER_SECRET"] == "s" and e["POKEPOD_RUNNER_SECRET_HOST"] == "dev.example.test"
    assert e["POKEPOD_BOT_APP"] == "https://dev.example.test/app"


class Workspace:
    def __init__(self, error=None):
        self.error = error

    def branch_head(self, key):
        return "a" * 40

    def ensure_worktree(self, key, parent=None):
        if self.error:
            raise RuntimeError(self.error)
        return Path("/wt") / key


class Runner:
    def __init__(self): self.requests = []

    def run(self, request):
        self.requests.append(request)
        return RunResult(0, False, request.run_dir / "output.jsonl", None)


class Prompts:
    def __init__(self, grants=None, skills=None): self._grants, self._skills = grants, skills or {}

    def role_prompt(self, role): return f"you are {role}"

    def tool_grants(self, role): return None if self._grants is None else self._grants.get(role, ())

    def skills(self, role): return tuple(self._skills.get(role, ()))


class Queries:
    def __init__(self, detail_): self._d = detail_
    def ticket_detail(self, key): return self._d
    def database_path(self): return "/db"


@pytest.fixture
def parts():
    state = MemoryBoardState()
    state.add_ticket("K-1", "ready_for_qa")
    commands = TicketCommands(lambda: MemoryBoardUnitOfWork(state), lambda: 1000.0, build_event_bus())
    runs, runner, ws = MemoryAgentRuns(), Runner(), Workspace()
    svc = AgentRunService(commands=commands, queries=Queries(detail("ready_for_qa")), runs=runs, workspace=ws,
                          runner=runner, prompts=Prompts(), runs_dir=Path("/runs"), clock=lambda: 1000.0)
    return state, svc, runs, runner, ws


def test_a_run_briefs_the_role_scopes_the_gateway_and_is_recorded(parts):
    state, svc, runs, runner, ws = parts
    result = svc.run("qa", "K-1", access=True, model="m", app_url="http://local",
                     bot_domain="bots.test", bot_credentials="/c")
    req = runner.requests[0]
    assert req.role == "qa" and req.access and req.model == "m" and req.worktree == Path("/wt/K-1")
    assert req.run_dir == Path("/runs/runs/K-1/qa-1000") and req.system_prompt.startswith("you are qa")
    assert "qa@bots.test" in req.system_prompt and req.prompt.startswith("Ticket K-1")
    assert req.gateway_env["POKEPOD_APP_URL"] == "http://local"
    assert (result.stage, result.role, result.run.exit_code) == ("ready_for_qa", "qa", 0)
    assert [(r.role, r.stage) for r in runs.runs_for("K-1")] == [("qa", "ready_for_qa")]


def test_a_branch_that_cannot_start_from_main_flags_the_ticket(parts):
    state, svc, runs, runner, _ = parts
    svc._workspace = Workspace(error="could not fetch the latest main")
    result = svc.run("dev", "K-1", access=True, model="m")
    assert result.run is None and runner.requests == []
    assert state.tickets["K-1"].flags == ["blocked"] and runs.runs_for("K-1") == []


def test_an_unknown_ticket_is_refused(parts):
    state, svc, *_ = parts
    svc._queries = Queries(None)
    with pytest.raises(BoardError, match="no ticket K-1"):
        svc.run("qa", "K-1", access=True, model="m")


GRANTS = {
    "dev": ("get_ticket", "move_ticket", "commit", "run_tests"),
    "qa": ("get_ticket", "start_app", "fetch_local", "approve_ticket"),
    "pr_review": ("get_ticket", "approve_ticket", "request_changes"),
}


@pytest.mark.parametrize("role", ["dev", "qa", "pr_review"])
def test_a_run_gets_the_tools_its_definition_grants(parts, role):
    state, svc, runs, runner, ws = parts
    svc._prompts = Prompts(GRANTS)
    svc.run(role, "K-1", access=True, model="m")
    req = runner.requests[-1]
    assert req.tools == GRANTS[role]
    assert req.gateway_env["POKEPOD_TOOLS"] == ",".join(GRANTS[role])


def test_a_role_with_no_grants_known_gets_no_tools_and_no_gateway_list(parts):
    state, svc, runs, runner, ws = parts
    svc._prompts = Prompts(grants=None)
    svc.run("qa", "K-1", access=True, model="m")
    req = runner.requests[-1]
    assert req.tools == () and "POKEPOD_TOOLS" not in req.gateway_env


def test_a_definition_with_no_grants_keeps_the_runners_profile(parts):
    state, svc, runs, runner, ws = parts
    svc._prompts = Prompts({})
    svc.run("qa", "K-1", access=True, model="m")
    req = runner.requests[-1]
    assert req.tools == () and "POKEPOD_TOOLS" not in req.gateway_env


def test_the_runner_gets_the_whole_task_not_just_the_ticket_brief(parts):
    state, svc, runs, runner, ws = parts
    svc._queries = Queries(detail("ready_for_qa", [{"author": "qa", "body": "my old verdict"},
                                                 {"author": "dev", "body": "fixed it"}]))
    svc.run("qa", "K-1", access=True, model="m")
    first = runner.requests[-1].prompt
    assert "- dev (" in first and "fixed it" in first and "my old verdict" not in first  # a role reviews afresh
    assert "Previous qa run on this ticket: none." in first
    svc.run("qa", "K-1", access=True, model="m")
    assert "Previous qa run on this ticket: ok" in runner.requests[-1].prompt


def test_a_triage_run_is_given_the_triage_report(parts):
    state, svc, runs, runner, ws = parts
    svc.run("triage", "K-1", access=True, model="m")
    assert "You have sent this ticket back 0 time(s) of 3 allowed." in runner.requests[-1].prompt


def test_a_run_carries_the_skills_its_definition_lists_and_a_role_with_none_carries_none(parts):
    state, svc, runs, runner, ws = parts
    svc._prompts = Prompts(skills={"qa": ("pr-review", "team-style")})
    svc.run("qa", "K-1", access=True, model="m")
    assert runner.requests[-1].skills == ("pr-review", "team-style")
    svc.run("pr_review", "K-1", access=True, model="m")
    assert runner.requests[-1].skills == ()


# --- run_command: what a person allowed reaches the gateway, and nothing else does ------------------------------------------

def test_the_commands_a_person_allowed_reach_the_gateway_environment_and_off_means_nothing():
    from pokepod.domain.execution.command_policy import Rule, rules_from_json
    e = env(role="dev", commands=(Rule("pnpm lint"), Rule("pnpm install --frozen-lockfile", True)), command_timeout=90,
            command_home="/runs/home/K-1")
    assert rules_from_json(e["POKEPOD_COMMANDS"]) == (Rule("pnpm lint"), Rule("pnpm install --frozen-lockfile", True))
    assert e["POKEPOD_COMMAND_TIMEOUT"] == "90" and e["POKEPOD_COMMAND_HOME"] == "/runs/home/K-1"
    assert "POKEPOD_COMMANDS" not in env()


def test_a_roles_allowed_commands_become_its_tool_grant_and_a_run_without_them_gets_none(parts):
    from pokepod.domain.execution.command_policy import Rule
    state, svc, runs, runner, ws = parts
    svc._prompts = Prompts(grants={"dev": ("get_ticket", "commit")})
    svc.run("dev", "K-1", access=True, model="m")
    assert runner.requests[-1].tools == ("get_ticket", "commit") and "POKEPOD_COMMANDS" not in runner.requests[-1].gateway_env
    svc.run("dev", "K-1", access=True, model="m", commands=(Rule("pnpm lint"),), command_timeout=30)
    req = runner.requests[-1]
    assert req.tools == ("get_ticket", "commit", "run_command") and req.gateway_env["POKEPOD_TOOLS"].endswith("run_command")
    assert req.gateway_env["POKEPOD_COMMAND_HOME"] == "/runs/home/K-1"
