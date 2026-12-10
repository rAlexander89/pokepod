"""Every run takes its permissions, tools and servers from Pokepod only: the exact command line and environment per role."""

import json
import subprocess

import pytest

from pokepod import plugin_api as api
from pokepod_claude_code import ClaudeCodeRunner
from pokepod_claude_code.runner import PROFILES

BIN = "/usr/local/bin/claude"
DENY = list(api.claude_lock.DENY)
NEW = frozenset({"--restricted", "--setting-sources"})


def _tree(tmp_path):
    wt = tmp_path / "tree"
    wt.mkdir(exist_ok=True)
    (wt / ".git").write_text("gitdir: /elsewhere\n")
    return wt


def _run(tmp_path, agent, flags=NEW, **kw):
    seen = {}

    def fake(argv, cwd, timeout, env=None):
        seen.update(argv=argv, env=env)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"type": "result", "result": "ok"}), stderr="")

    fake.takes_env = True
    kw.setdefault("workdir", str(_tree(tmp_path)))
    request = api.AgentRunRequest(agent=agent, prompt="Do it", system_prompt="rules", model="m", run_dir=str(tmp_path / "run"),
                                  timeout_seconds=60.0, env={}, **kw)
    ClaudeCodeRunner(gateway_command=["python", "-m", "gateway"], claude_bin=BIN, runner=fake, flags=lambda: flags).run(request)
    return seen["argv"], seen["env"]


@pytest.mark.parametrize("role", sorted(PROFILES))
def test_the_exact_command_for_every_role(tmp_path, role):
    argv, env = _run(tmp_path, role)
    spec = PROFILES[role]
    run_dir, wt = tmp_path / "run", tmp_path / "tree"
    assert argv == [
        BIN, "-p", "Do it", "--model", "m", "--append-system-prompt", "rules", "--output-format", "stream-json", "--verbose",
        "--mcp-config", str(run_dir / "gateway.json"), "--strict-mcp-config", "--setting-sources", "",
        *(["--restricted"] if spec.get("no_gateway") else []),
        "--tools", *spec["builtin_tools"], "--allowedTools", *spec["allowed_tools"], "--add-dir", str(wt),
        "--disallowedTools", *DENY, "--permission-mode", "default", "--no-session-persistence"]
    assert env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1" and env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert (env.get("GIT_ALLOW_PROTOCOL") == "none") == bool(spec.get("no_gateway"))


def test_an_older_cli_is_not_given_a_flag_it_does_not_have(tmp_path):
    argv, _ = _run(tmp_path, "naked", flags=frozenset())
    assert "--restricted" not in argv and argv[argv.index("--setting-sources") + 1] == ""


def test_a_run_with_its_own_shell_has_no_way_to_a_remote(tmp_path, monkeypatch):
    for name in api.claude_lock.NO_REMOTE_DROP:
        monkeypatch.setenv(name, "x")
    _, naked = _run(tmp_path, "naked")
    _, dev = _run(tmp_path, "dev")
    assert not set(api.claude_lock.NO_REMOTE_DROP) & set(naked) and naked["GIT_TERMINAL_PROMPT"] == "0"
    assert dev["SSH_AUTH_SOCK"] == "x"  # the gateway's own git is left as it was


def test_git_cannot_push_with_that_environment(tmp_path):
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    run = lambda *a, **kw: subprocess.run(a, capture_output=True, text=True, **kw)
    run("git", "init", "--bare", str(origin))
    run("git", "clone", str(origin), str(work))
    env = api.claude_lock.locked_env({"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}, no_remote=True)
    run("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-m", "c", cwd=work)
    push = run("git", "-C", str(work), "push", "origin", "HEAD", env=env)
    assert push.returncode != 0 and "not allowed" in push.stderr


def test_the_repos_claude_md_reaches_every_arm_the_same_way_and_the_persons_own_does_not(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "CLAUDE.md").write_text("PERSONAL")
    monkeypatch.setenv("HOME", str(home))
    (_tree(tmp_path) / "CLAUDE.md").write_text("REPO RULES")
    prompts = {}
    for role in ("naked", "dev", "staff", "judge"):
        argv, _ = _run(tmp_path, role)
        prompts[role] = argv[argv.index("--append-system-prompt") + 1]
    assert set(prompts.values()) == {"rules\n\nThe repository's CLAUDE.md:\n\nREPO RULES"}


def test_a_claude_md_that_links_out_of_the_repo_is_not_read(tmp_path):
    (tmp_path / "secret.md").write_text("SECRET")
    (_tree(tmp_path) / "CLAUDE.md").symlink_to(tmp_path / "secret.md")
    assert api.claude_lock.repo_memory(tmp_path / "tree") == ""


def test_only_the_provider_settings_are_carried_over_from_the_persons_file(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps({
        "permissions": {"allow": ["Bash(*)"]},
        "env": {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "us-east-1", "SOMETHING_ELSE": "no"}}))
    env = api.claude_lock.locked_env({"HOME": str(tmp_path), "AWS_REGION": "eu-west-1"})
    assert env["CLAUDE_CODE_USE_BEDROCK"] == "1" and env["AWS_REGION"] == "eu-west-1" and "SOMETHING_ELSE" not in env


def test_listed_skills_are_the_only_ones_handed_over(tmp_path, monkeypatch):
    home = tmp_path / "home"
    for name in ("wanted", "other"):
        (home / ".claude" / "skills" / name).mkdir(parents=True)
        (home / ".claude" / "skills" / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\n")
    monkeypatch.setenv("HOME", str(home))
    argv, _ = _run(tmp_path, "pr_review", skills=("wanted",))
    plugin = tmp_path / "run" / "skills-plugin"
    assert argv[argv.index("--plugin-dir") + 1] == str(plugin)
    assert [p.name for p in (plugin / "skills").iterdir()] == ["wanted"]


# --restricted and `--setting-sources ""` both lose a connector set up in the user settings, so neither is used here
@pytest.mark.parametrize("flags", [NEW, frozenset()])
def test_a_connector_run_keeps_the_connectors_and_drops_the_rest(tmp_path, flags):
    lock = ["--setting-sources", "user", "--settings", '{"disableAllHooks": true}']
    seen = {}

    def fake(argv, cwd, timeout):
        seen["argv"] = argv
        init = {"type": "system", "subtype": "init", "mcp_servers": [{"name": "atlassian", "status": "connected"}]}
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(init), stderr="")

    ClaudeCodeRunner(gateway_command=["g"], claude_bin=BIN, runner=fake, flags=lambda: flags).run(api.AgentRunRequest(
        agent="jira", prompt="p", system_prompt="s", model="", workdir=None, run_dir=str(tmp_path / "run"), timeout_seconds=5.0,
        external_tools=("mcp__atlassian__getJiraIssue",), env={}))
    argv = seen["argv"]
    start = argv.index("--verbose") + 1
    assert argv[start:start + len(lock)] == lock
    assert "--strict-mcp-config" not in argv and "--restricted" not in argv
    assert argv[argv.index("--disallowedTools") + 1: argv.index("--permission-mode")] == DENY
