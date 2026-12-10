"""The resolution registry: every step, check and prerequisite has a way to heal itself, and the rules every fix keeps."""

import pytest

from pokepod.application.workspace import resolution_memory as memo
from pokepod.domain.workspace import resolution as res
from pokepod.domain.workspace import resolve_evidence as evidence
from pokepod.domain.workspace import resolvers
from pokepod.domain.workspace import setup_steps
from pokepod.domain.workspace.resolution import Action, Diagnosis, Failure


def _failure(check, kind):
    return Failure(check, kind, f"{check} {kind} failed: AWS_PROFILE is not set; run `pnpm install` --profile dev", subject="link")


@pytest.mark.parametrize("check, kind", resolvers.all_failures_kinds())
def test_every_failure_kind_has_a_diagnosis_and_either_a_fix_or_a_reasoned_instruction(check, kind):
    found = resolvers.candidates(_failure(check, kind), {})
    assert found, f"{check}/{kind} offers nothing"
    for c in found:
        d, a = c.diagnosis, c.action
        assert d.summary and d.cause and d.why and d.confidence in res.CONFIDENCE
        assert a.label
        if a.runnable:
            assert a.command and a.touches, "a fix says exactly what it runs and what it touches"
        else:
            assert a.steps and a.who, "a person's part says what to do and who can"
        if a.kind == res.OPERATOR:
            assert a.request, "an operator-only fix comes with a message to send"
    assert found[0].action.id, "every action has an id, so it is never offered twice"


def test_a_check_cannot_be_registered_without_a_resolver():
    with pytest.raises(ValueError, match="no resolver"):
        resolvers.Entry("nope", "Nope", resolvers.DOCTOR, {"broken": None})
    with pytest.raises(ValueError, match="no way to fail"):
        resolvers.Entry("nothing", "Nothing", resolvers.DOCTOR)
    with pytest.raises(ValueError, match="registered twice"):
        resolvers.register(resolvers.REGISTRY["git"])


def test_every_setup_step_doctor_check_prerequisite_and_start_failure_is_registered():
    for step in setup_steps.IDS:
        assert step in resolvers.REGISTRY, f"setup step {step} has no resolution"
    for name, (check, kind) in resolvers.DOCTOR_NAMES.items():
        assert resolvers.known(check, kind), f"doctor check {name} has no resolution"
    for check in resolvers.PREREQ_IDS + resolvers.START_IDS:
        assert resolvers.REGISTRY[check].kinds
    for entry in resolvers.REGISTRY.values():
        for owner in entry.delegates:
            assert owner in resolvers.REGISTRY, f"{entry.id} shows {owner}, which is not registered"


def test_start_failure_states_and_log_kinds_all_have_resolutions():
    from pokepod.domain.execution.app_failure import SUMMARIES
    from pokepod.domain.shared import start_error
    for state in SUMMARIES:
        assert resolvers.known("app_start_failure", state), f"start failure {state} has no resolution"
    for kind in (start_error.MISSING_VAR, start_error.MISSING_FILE, start_error.EXPIRED_LOGIN, start_error.SERVICE_DOWN,
                 start_error.PORT_IN_USE, start_error.WRONG_SCRIPT, start_error.OTHER, start_error.MISSING_TOOL,
                 start_error.MISSING_DEPS, start_error.WRONG_NODE):
        assert resolvers.known("start_error", kind), f"log kind {kind} has no resolution"
    from pokepod.domain.workspace.app_prereqs import MET, MISSING, CONFIRM  # noqa: F401  (the row kinds below are the ones it emits)
    for row_kind in ("aws", "docker", "container", "node", "tool", "deps", "build", "env", "seed", "migrate"):
        got = resolvers.from_prereq_row("link", {"kind": row_kind, "state": "missing", "label": "x", "fix": "y"})
        assert got and resolvers.known(got.check, got.kind), f"prerequisite {row_kind} has no resolution"


def test_the_summary_counts_the_steps_that_heal_from_the_registry():
    assert resolvers.coverage() == {"steps": 10, "healing": 10, "missing": []}
    assert resolvers.coverage_line() == "10 of 10 steps can resolve their own failures"


def test_an_unknown_failure_still_gets_the_exact_instruction_for_a_person():
    found = resolvers.candidates(Failure("no_such_check", "x", "it broke"), {})
    assert found[0].action.kind == res.PERSON and found[0].action.steps and found[0].diagnosis.confidence == res.GUESS


# --- the claude code access example from the issue ------------------------------------------------------------------

def test_claude_code_access_shows_the_exact_command_and_a_run_button():
    c = resolvers.candidates(Failure("claude_code_access", "not_enabled", "not enabled"), {})[0]
    assert c.action.kind == res.RUN and c.action.command == "pokepod model set --enable-claude-code" and c.action.runnable
    assert "workflow.json" in c.action.touches and c.diagnosis.confidence == res.SURE


def test_when_the_person_may_not_change_it_the_button_becomes_a_request_to_copy():
    c = resolvers.candidates(Failure("claude_code_access", "not_enabled", "not enabled"), {"locked": True})[0]
    assert c.action.kind == res.OPERATOR and not c.action.runnable
    assert c.action.who and "Claude Code access" in c.action.request


def test_an_aws_login_that_has_expired_starts_the_sign_in_for_the_named_profile_and_says_what_to_do_next():
    f = Failure("prereq_aws", "expired_login", "Token is expired. run `aws sso login --profile dev-a`", subject="link")
    a = resolvers.candidates(f, {})[0].action
    assert a.kind == res.START and a.argv == ("aws", "sso", "login", "--profile", "dev-a") and a.steps


def test_a_role_that_is_not_assigned_is_a_message_to_send_not_a_button():
    a = resolvers.candidates(Failure("prereq_aws", "no_access", "access denied", subject="link"), {})[0].action
    assert a.kind == res.OPERATOR and "AWS" in a.request


# --- what a command may do ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("argv", [("sudo", "rm", "x"), ("rm", "-rf", "node_modules"), ("git", "push"), ("git", "merge", "main"),
                                  ("gh", "pr", "merge", "3"), ("aws", "configure", "set", "x"), ("npm", "publish"),
                                  ("sh", "-c", "echo hi"), ("find", ".", "-delete"), ("curl", "https://x")])
def test_a_command_that_could_delete_push_merge_or_change_a_credential_needs_its_own_confirm(argv):
    assert res.danger(argv)


@pytest.mark.parametrize("argv", [("pokepod", "model", "set", "--enable-claude-code"), ("aws", "sso", "login", "--profile", "dev"),
                                  ("docker", "compose", "up", "-d"), ("pnpm", "install"), ("claude", "auth", "login"),
                                  ("open", "-a", "Docker"), ("corepack", "enable")])
def test_the_fixes_pokepod_offers_do_not_need_a_second_confirm(argv):
    assert res.danger(argv) == ""


def test_sudo_curl_and_ssh_are_never_run_as_a_fix():
    for argv in (("sudo", "x"), ("curl", "http://x"), ("ssh", "host")):
        assert res.never(argv)
    assert not res.never(("docker", "compose", "up"))


def test_a_proposed_action_must_say_what_it_does():
    with pytest.raises(ValueError):
        Action(res.RUN, "x")
    with pytest.raises(ValueError):
        Action(res.PERSON, "x")
    with pytest.raises(ValueError):
        Action(res.OPERATOR, "x", steps=("a",))


def test_text_in_a_failure_is_redacted_when_it_is_made():
    f = Failure("jira", "other", "401 with token ghp_" + "a" * 30 + " and API_TOKEN=hunter2secret")
    assert "ghp_" not in f.text and "hunter2secret" not in f.text


def test_the_same_failure_has_the_same_id_whatever_numbers_change():
    a = Failure("prereq_docker", "not_running", "Docker is not running (took 12 s)", "link")
    b = Failure("prereq_docker", "not_running", "Docker is not running (took 31 s)", "link")
    assert a.id == b.id


def test_a_fix_that_worked_before_comes_first_and_one_that_failed_comes_last():
    cands = resolvers.candidates(Failure("app_start", "saved_command_fails", "did not start"), {})
    assert len(cands) >= 3
    from pokepod.domain.board import fix_memory as memory
    worked = {"fix_key": memory.fix_key("resolved", cands[2].action.command or cands[2].action.label, []), "verdict": "worked"}
    failed = {"fix_key": memory.fix_key("resolved", cands[0].action.command or cands[0].action.label, []), "verdict": "did_not_work"}
    ranked = memo.rank(cands, [worked, failed])
    assert ranked[0].action.id == cands[2].action.id and ranked[-1].action.id == cands[0].action.id


def test_candidates_are_never_offered_twice():
    cands = resolvers.candidates(Failure("app_start", "saved_command_fails", "x"), {})
    tried = [res.Tried(cands[0].action.id, "x", "x", "still failing")]
    assert cands[0].action.id not in [c.action.id for c in res.unused(cands, tried)]


# --- reading only -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("argv", [("git", "--version"), ("docker", "info"), ("claude", "auth", "status"), ("which", "pnpm"),
                                  ("aws", "sts", "get-caller-identity", "--profile", "dev")])
def test_these_read_only_commands_are_allowed(argv):
    assert evidence.allowed(argv)


@pytest.mark.parametrize("argv", [("rm", "-rf", "x"), ("git", "push"), ("docker", "run", "x"), ("aws", "sso", "login"),
                                  ("which", "x; rm -rf /"), ("aws", "sts", "get-caller-identity", "--profile", "a b"), ("sh", "-c", "ls"),
                                  ("git", "--version", "--exec-path=/tmp")])
def test_nothing_else_is_ever_run_to_investigate(argv):
    assert evidence.allowed(argv) == ""


def test_every_probe_the_plans_name_is_on_the_allow_list_and_the_investigator_holds_no_write_tool():
    for check, kind in resolvers.all_failures_kinds():
        for name, argv in evidence.plan(Failure(check, kind, "run `aws sso login --profile dev`", "link")):
            assert evidence.allowed(argv), f"{check}/{kind} would investigate with {argv}"
    for tool in ("Write", "Edit", "Bash", "NotebookEdit", "run_command", "move_ticket", "commit"):
        assert tool not in evidence.READ_ONLY_TOOLS


def test_diagnosis_says_how_sure_it_is_and_refuses_an_unknown_confidence():
    d = Diagnosis("a", "b", "c", res.GUESS)
    assert "guess" in d.says.lower()
    with pytest.raises(ValueError):
        Diagnosis("a", "b", "c", "certain")


def test_the_resolver_role_holds_read_only_tools_and_no_shell_or_write_tool():
    """The resolver agent's tools, as every layer that grants them lists them, are all on the read-only list."""
    import json
    from pathlib import Path
    from pokepod.application.workspace.resolver_agent import TOOLS
    from pokepod.domain.workspace.resolve_evidence import READ_ONLY_TOOLS
    assert set(TOOLS) <= set(READ_ONLY_TOOLS)
    root = Path(__file__).resolve().parents[2]
    runner = (root / "plugins/rAlexander89/claude-code/pokepod_claude_code/runner.py").read_text()
    block = runner[runner.index('PROFILES["resolver"]'):].split("}", 1)[0]
    for write in ("Write", "Edit", "Bash", "NotebookEdit", "run_command", "commit", "git_push"):
        assert write not in block, write
    seeds = json.loads((root / "plugins/rAlexander89/agents/pokepod_agents/seeds.json").read_text())
    assert any(s["agent_id"] == "resolver" for s in seeds)
