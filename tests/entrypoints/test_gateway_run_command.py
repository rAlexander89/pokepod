"""run_command through the gateway, with real processes: what runs, what is refused, and what is recorded.
The policy's own cases (each denial on its own) are in tests/domain/test_command_policy.py."""
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from pokepod.adapters.runner import shell
from pokepod.domain.execution import run_env
from pokepod.domain.execution import command_policy as cp
from pokepod.entrypoints import gateway as gateway_server
from tests.builders import board_over, git, migrated, payload, sync, ticket

PY = "python3"
sandboxed = pytest.mark.skipif(not os.path.exists(shell.SANDBOX_EXEC), reason="needs the macOS sandbox")


@pytest.fixture
def db(tmp_path):
    p = migrated(tmp_path)
    with board_over(p) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
    return p


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "wt"
    r.mkdir()
    git(["init", "-q", "-b", "main"], r)
    (r / "a.txt").write_text("hello\n")
    git(["add", "-A"], r)
    git(["commit", "-q", "-m", "base"], r)
    git(["checkout", "-q", "-b", "pp-ABC-1"], r)
    return r


def gw(db, repo, rules=None, role="dev", timeout=None, home=None):
    env = {"POKEPOD_ROLE": role, "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(db), "POKEPOD_WORKTREE": str(repo)}
    if rules is not None:
        env["POKEPOD_COMMANDS"] = cp.rules_to_json(rules)
    if timeout:
        env["POKEPOD_COMMAND_TIMEOUT"] = str(timeout)
    if home:
        env["POKEPOD_COMMAND_HOME"] = str(home)
    return gateway_server.Gateway(gateway_server.Scope(env))


def run(g, command):
    r = g.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"name": "run_command", "arguments": {"command": command}}})["result"]
    text = r["content"][0]["text"]
    return r["isError"], (text if r["isError"] else json.loads(text))


def notes(db, tmp_path):
    from pokepod.bootstrap import Container
    with Container(db, tmp_path / "workflow.json").session() as s:
        return s.tickets.notes("ABC-1", "command")


ALL = (cp.Rule("pwd"), cp.Rule("ls *"), cp.Rule("cat *"), cp.Rule("sleep *"), cp.Rule(f"{PY} *"), cp.Rule("git *"))


# --- off by default ----------------------------------------------------------------------------------------------------

def test_with_no_entries_every_command_is_refused_and_says_how_to_enable_it(db, repo, tmp_path):
    for g in (gw(db, repo), gw(db, repo, rules=[])):
        failed, text = run(g, "pwd")
        assert failed and "denied" in text and "Settings" in text and "Agent commands" in text
    assert any("denied" in n for n in notes(db, tmp_path))


def test_a_broken_policy_value_in_the_environment_means_no_commands(db, repo):
    g = gateway_server.Gateway(gateway_server.Scope({"POKEPOD_ROLE": "dev", "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(db),
                                                     "POKEPOD_WORKTREE": str(repo), "POKEPOD_COMMANDS": "{not json"}))
    assert run(g, "pwd")[0] is True


@pytest.mark.parametrize("role", ["pr_review", "perf_review", "product", "staff", "triage", "pr_agent"])
def test_a_role_that_may_not_have_a_shell_is_refused_even_when_the_environment_allows_commands(db, repo, role):
    failed, text = run(gw(db, repo, rules=ALL, role=role), "pwd")
    assert failed and "never available" in text


@pytest.mark.parametrize("role", ["dev", "performance", "qa"])
def test_dev_performance_and_qa_can_run_an_allowed_command(db, repo, role):
    failed, out = run(gw(db, repo, rules=ALL, role=role), "pwd")
    assert not failed and out["exit_code"] == 0


# --- the allowed path ----------------------------------------------------------------------------------------------------

def test_an_allowed_command_runs_in_the_worktree_and_returns_exit_code_and_output(db, repo, tmp_path):
    g = gw(db, repo, rules=ALL)
    failed, out = run(g, "pwd")
    assert not failed and out["exit_code"] == 0 and Path(out["output_tail"].strip()).resolve() == repo.resolve()
    failed, out = run(g, "cat a.txt")
    assert out["output_tail"] == "hello\n"
    failed, out = run(g, "ls nothing-here")
    assert not failed and out["exit_code"] != 0 and "nothing-here" in out["output_tail"]  # a failing command is a result, not a refusal
    assert out["duration_s"] >= 0 and out["timed_out"] is False


def test_the_working_directory_cannot_leave_the_worktree(db, repo):
    g = gw(db, repo, rules=ALL)
    assert Path(run(g, "pwd")[1]["output_tail"].strip()).resolve() == repo.resolve()
    for command in ("ls ..", "ls ../..", f"ls {repo.parent}", "cat /etc/hosts", "pwd && ls .."):
        assert run(g, command)[0] is True, command


def test_a_chain_runs_in_order_and_stops_at_the_first_failure(db, repo):
    g = gw(db, repo, rules=ALL)
    failed, out = run(g, "cat a.txt && cat missing.txt && pwd")
    assert not failed and out["exit_code"] != 0 and "hello" in out["output_tail"] and "missing.txt" in out["output_tail"]
    assert str(repo.resolve()) not in out["output_tail"]  # the third command never ran


def test_a_command_not_found_is_a_result(db, repo):
    failed, out = run(gw(db, repo, rules=[cp.Rule("no-such-program-xyz *")]), "no-such-program-xyz a")
    assert not failed and out["exit_code"] == 127 and "not found" in out["output_tail"]


def test_a_program_in_the_worktree_is_not_found_by_name(db, repo):
    """A planted `./bin/tool` cannot shadow a program: bare names are looked up on the machine's PATH, never in the worktree."""
    (repo / "pnpm").write_text("#!/bin/sh\necho planted\n")
    (repo / "pnpm").chmod(0o755)
    failed, out = run(gw(db, repo, rules=[cp.Rule("pnpm *")]), "pnpm lint")
    assert out["exit_code"] == 127 or "planted" not in out["output_tail"]


# --- the environment -------------------------------------------------------------------------------------------------------

def test_the_environment_is_scrubbed(db, repo, tmp_path, monkeypatch):
    for name, value in {"GH_TOKEN": "ghp_x", "GITHUB_TOKEN": "ghp_y", "SSH_AUTH_SOCK": "/tmp/agent.sock", "AWS_SECRET_ACCESS_KEY": "aws",
                        "AWS_ACCESS_KEY_ID": "aws", "ANTHROPIC_API_KEY": "sk-x", "NPM_TOKEN": "npm", "POKEPOD_RUNNER_SECRET": "r",
                        "JIRA_API_TOKEN": "j", "MY_PASSWORD": "p"}.items():
        monkeypatch.setenv(name, value)
    home = tmp_path / "runhome"
    g = gw(db, repo, rules=ALL, home=home)
    failed, out = run(g, f"{PY} -c 'import os, json; print(json.dumps(dict(os.environ)))'")
    assert not failed and out["exit_code"] == 0, out
    child = json.loads(out["output_tail"])
    print(sorted(child))
    # the host's own names, plus only those on the short list of the person's own that tools need (toolchain managers, locale,
    # proxy and certificates, the cloud profile and region): never a name that is not on it
    listed = set(run_env.for_command(dict(os.environ)))
    assert set(child) <= set(shell.scrubbed_env(home=home, path="x")) | listed | {"__CF_USER_TEXT_ENCODING", "LC_CTYPE", "PWD", "SHLVL", "_"}
    assert not [n for n in child if any(w in n for w in ("TOKEN", "SECRET", "KEY", "PASSWORD", "SSH_AUTH", "POKEPOD"))]
    assert not [n for n in child if "AWS" in n and n not in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_SDK_LOAD_CONFIG", "AWS_PAGER")]
    assert "GITHUB_TOKEN" not in child and "AWS_SECRET_ACCESS_KEY" not in child
    assert Path(child["HOME"]).resolve() == home.resolve() and child["HOME"] != os.path.expanduser("~")
    assert str(repo.resolve()) not in child["PATH"].split(os.pathsep) and "" not in child["PATH"].split(os.pathsep)


def test_a_relative_or_worktree_directory_never_reaches_the_path(tmp_path):
    wt = tmp_path / "w"; (wt / "bin").mkdir(parents=True)
    path = shell.clean_path(f"{wt / 'bin'}:bin::.:/usr/bin:{wt}", wt)
    assert str(wt) not in path and "bin:" not in path.split("/usr/bin")[0] and "/usr/bin" in path.split(os.pathsep)


def test_git_in_a_command_has_no_credentials_or_remote_reach(db, repo):
    failed, out = run(gw(db, repo, rules=[cp.Rule(f"{PY} *")]),
                      f"{PY} -c 'import os; print(os.environ[\"GIT_SSH_COMMAND\"], os.environ[\"GIT_TERMINAL_PROMPT\"], os.environ[\"GIT_CONFIG_NOSYSTEM\"])'")
    assert out["output_tail"].split() == ["/usr/bin/false", "0", "1"]


# --- time and output ----------------------------------------------------------------------------------------------------------

def test_a_timeout_kills_the_command_and_everything_it_started(db, repo):
    program = ("import subprocess, sys, time\n"
               "p = subprocess.Popen(['sleep', '120'])\nprint(p.pid, flush=True)\ntime.sleep(120)\n")
    (repo / "hang.py").write_text(program)
    g = gw(db, repo, rules=ALL, timeout=2)
    started = time.monotonic()
    failed, out = run(g, f"{PY} hang.py")
    assert not failed and out["timed_out"] is True and out["exit_code"] is None and "killed" in out["output_tail"]
    assert time.monotonic() - started < 30
    grandchild = int(out["output_tail"].split()[0])
    time.sleep(0.3)
    with pytest.raises(ProcessLookupError):
        os.kill(grandchild, 0)  # the child of the command is gone too: the whole process group was killed


def test_a_command_that_leaves_something_running_does_not_leave_it_running(db, repo):
    (repo / "bg.py").write_text("import subprocess\np = subprocess.Popen(['sleep', '120'])\nprint(p.pid, flush=True)\n")
    failed, out = run(gw(db, repo, rules=ALL), f"{PY} bg.py")
    pid = int(out["output_tail"].split()[0])
    time.sleep(0.3)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_output_is_capped_to_a_tail_and_a_flood_is_killed(tmp_path):
    wt = tmp_path / "w"; wt.mkdir()
    (wt / "flood.py").write_text("import sys\nwhile True:\n    sys.stdout.write('x' * 1000 + '\\n')\n")
    (wt / "many.py").write_text("for i in range(3000):\n    print('line', i)\n")
    sh = shell.ScopedShell(wt, tail=500, max_bytes=2_000_000)
    res = sh.run([cp.Step((PY, "many.py"), False, "p")], timeout=60)
    assert len(res["output_tail"]) <= 500 and res["output_tail"].rstrip().endswith("line 2999") and res["exit_code"] == 0
    started = time.monotonic()
    res = sh.run([cp.Step((PY, "flood.py"), False, "p")], timeout=60)
    assert res["output_capped"] is True and time.monotonic() - started < 30 and "MiB of output" in res["output_tail"]


# --- the sandbox (macOS) --------------------------------------------------------------------------------------------------------

def _listener():
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(5)
    return srv  # connections wait in the listen backlog; the kernel accepts them, so nothing needs to call accept()


CONNECT = "import socket,sys\ns=socket.socket(); s.settimeout(5)\ntry:\n    s.connect(('127.0.0.1', int(sys.argv[1]))); print('connected')\nexcept OSError as e:\n    print('blocked', e)\n"


@sandboxed
def test_the_network_is_off_unless_the_pattern_says_it_may_be_used(db, repo):
    srv = _listener()
    (repo / "connect.py").write_text(CONNECT)
    port = srv.getsockname()[1]
    try:
        off = run(gw(db, repo, rules=[cp.Rule(f"{PY} *")]), f"{PY} connect.py {port}")[1]
        on = run(gw(db, repo, rules=[cp.Rule(f"{PY} *", network=True)]), f"{PY} connect.py {port}")[1]
    finally:
        srv.close()
    assert off["output_tail"].startswith("blocked") and off["network"] == "blocked"
    assert on["output_tail"].startswith("connected")


@sandboxed
def test_a_command_cannot_read_the_real_homes_secrets_or_write_outside(tmp_path):
    fake_home = tmp_path / "realhome"; (fake_home / ".ssh").mkdir(parents=True); (fake_home / ".ssh" / "id_rsa").write_text("KEY")
    (fake_home / ".config" / "gh").mkdir(parents=True); (fake_home / ".config" / "gh" / "hosts.yml").write_text("token")
    wt = tmp_path / "w"; wt.mkdir()
    db_file = tmp_path / "board.sqlite"; db_file.write_text("x")
    outside = Path(os.path.expanduser("~")) / ".pokepod-sandbox-test"
    (wt / "probe.py").write_text(
        "import sys\nfor p in sys.argv[1:]:\n    try:\n        open(p).read(); print('read', p)\n    except OSError:\n        print('denied', p)\n"
        f"try:\n    open({str(outside)!r}, 'w').write('x'); print('wrote outside')\nexcept OSError:\n    print('write denied')\n")
    try:
        sh = shell.ScopedShell(wt, real_home=str(fake_home), protected=[str(db_file)])
        res = sh.run([cp.Step((PY, "probe.py"), False, "p")], 30)
        lines = res["output_tail"].splitlines()
        assert "write denied" in lines and not outside.exists()
        res = shell.ScopedShell(wt, real_home=str(fake_home), protected=[str(db_file)]).run(
            [cp.Step((PY, "-c", f"print('db', open({str(db_file)!r}).read())"), False, "p")], 30)
        assert "Operation not permitted" in res["output_tail"] or "PermissionError" in res["output_tail"]
        for secret in (fake_home / ".ssh" / "id_rsa", fake_home / ".config" / "gh" / "hosts.yml"):
            res = sh.run([cp.Step((PY, "-c", f"print(open({str(secret)!r}).read())"), False, "p")], 30)
            assert "KEY" not in res["output_tail"] and "token" not in res["output_tail"] and res["exit_code"] != 0
    finally:
        outside.unlink(missing_ok=True)


# --- each denial through the gateway, recorded ----------------------------------------------------------------------------------------

DENIED = [
    "git push", "git push origin pp-ABC-1", "git remote add x y", "git config user.name x", "git fetch", "git pull", "git branch -D main",
    "git branch -d main", "git checkout main", "git switch main", "git worktree add ../x", "git filter-branch --all",
    "curl http://x", "wget http://x", "ssh host", "scp a h:b", "nc -l 1", "rm -rf /", "rm -rf ..", "sudo ls", "chmod -R 777 .", "chown me a",
    "cat ~/.ssh/id_rsa", "ls ~/.aws", "cat .aws/credentials", "ls ~/.config/gh", "env", "printenv", "printenv PATH", "sh -c pwd",
    "cat workflow.json", "pwd; pwd", "pwd | cat", "pwd > out.txt", "pwd < a.txt", "pwd &", "pwd || pwd", "cat $(pwd)", "cat `pwd`",
    "cat ../x", "cat /etc/passwd", "pwd\npwd", "git -C .. status", "cat .git/config",
]


@pytest.mark.parametrize("command", DENIED)
def test_each_always_denied_command_is_refused_by_the_gateway_even_when_allowed_by_a_pattern(db, repo, tmp_path, command):
    rules = ALL + tuple(cp.Rule(c) for c in ("curl *", "wget *", "ssh *", "scp *", "nc *", "rm *", "sudo *", "chmod *", "chown *",
                                              "env", "printenv *", "sh *", "git *"))
    failed, text = run(gw(db, repo, rules=rules), command)
    assert failed and "denied" in text, (command, text)
    assert (repo / "out.txt").exists() is False
    assert any(n.startswith("denied:") for n in notes(db, tmp_path))


def test_a_symlink_out_of_the_worktree_is_refused(db, repo, tmp_path):
    secret_dir = tmp_path / "outside"; secret_dir.mkdir(); (secret_dir / "secret.txt").write_text("TOP SECRET")
    (repo / "link").symlink_to(secret_dir)
    (repo / "filelink").symlink_to(secret_dir / "secret.txt")
    g = gw(db, repo, rules=ALL)
    for command in ("cat link/secret.txt", "cat filelink", "ls link", "cat ./link/../outside/secret.txt", f"cat {repo}/link/secret.txt", "cat link"):
        failed, text = run(g, command)
        assert failed and "TOP SECRET" not in text and ("symlink" in text or "outside the worktree" in text), (command, text)


def test_the_pokepod_database_and_config_cannot_be_named(db, repo, tmp_path):
    cfg = tmp_path / "workflow.json"; cfg.write_text("{}")
    g = gw(db, repo, rules=ALL)
    for target in (db, cfg):
        failed, text = run(g, f"cat {target}")
        assert failed and "denied" in text, target


def test_a_url_in_a_pattern_without_network_is_refused(db, repo):
    failed, text = run(gw(db, repo, rules=[cp.Rule("cat *")]), "cat https://example.com/x")
    assert failed and "network" in text


# --- the audit trail ------------------------------------------------------------------------------------------------------------------------

def test_every_call_and_every_denial_is_a_note_on_the_ticket(db, repo, tmp_path):
    g = gw(db, repo, rules=ALL)
    run(g, "pwd")
    run(g, "ls nothing-here")
    run(g, "git push")
    run(g, "cat a.txt && curl x")
    recorded = notes(db, tmp_path)
    assert len(recorded) == 4
    text = "\n".join(recorded)
    assert "exit 0 in" in text and "| pwd" in text
    assert "exit 1 in" in text or "exit 2 in" in text
    assert "denied: git push is never allowed" in text and "| git push" in text
    assert "denied: curl is never allowed" in text


def test_a_timeout_is_recorded_as_one(db, repo, tmp_path):
    run(gw(db, repo, rules=ALL, timeout=1), "sleep 30")
    assert "timed out in" in notes(db, tmp_path)[0]


def test_the_note_keeps_a_long_command_short(db, repo, tmp_path):
    run(gw(db, repo, rules=ALL), "cat " + "a" * 1500)
    assert all(len(n) < 600 for n in notes(db, tmp_path))


# --- the tool list ------------------------------------------------------------------------------------------------------------------------------

def test_only_dev_performance_and_qa_profiles_name_the_tool_and_no_role_has_a_shell():
    from pokepod_claude_code.runner import PROFILES
    named = {role for role, spec in PROFILES.items() if "mcp__gateway__run_command" in spec["allowed_tools"]}
    assert named == {"dev", "performance", "qa"}
    for role, spec in PROFILES.items():
        assert "Bash" not in spec["allowed_tools"], role  # never an unscoped shell
        # "naked" (paired runs: plain Claude Code) has the Bash tool, allowed only for read-only git and ls
        assert "Bash" not in spec["builtin_tools"] or role == "naked", role
    scoped = [t for t in PROFILES["naked"]["allowed_tools"] if t.startswith("Bash")]
    assert scoped == ["Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git show:*)", "Bash(ls:*)"]
    assert "run_command" in {t["name"] for t in gateway_server.TOOLS}


def test_a_run_whose_grants_leave_the_tool_out_is_not_offered_it(db, repo):
    g = gateway_server.Gateway(gateway_server.Scope({"POKEPOD_ROLE": "dev", "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(db),
                                                     "POKEPOD_WORKTREE": str(repo), "POKEPOD_TOOLS": "get_ticket",
                                                     "POKEPOD_COMMANDS": cp.rules_to_json(ALL)}))
    assert "run_command" not in {t["name"] for t in g.offered()}
    failed, text = run(g, "pwd")
    assert failed and "not granted" in text
