import io
import json

import pytest

from pokepod.entrypoints import gateway as gateway_server
from tests.builders import migrated, board_over, payload, sync, ticket


def rpc(gw, method, params=None, mid=1):
    return gw.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})


@pytest.fixture
def db(tmp_path):
    p = migrated(tmp_path)
    with board_over(p) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
    return p


def gw(db, role="dev", key="ABC-1", worktree=None, test_cmd=""):
    return gateway_server.Gateway(gateway_server.Scope({
        "POKEPOD_ROLE": role, "POKEPOD_KEY": key, "POKEPOD_DB": str(db),
        "POKEPOD_WORKTREE": str(worktree) if worktree else "", "POKEPOD_TEST_CMD": test_cmd}))


def call(g, name, args=None):
    r = rpc(g, "tools/call", {"name": name, "arguments": args or {}})
    return r["result"]


def test_scope_needs_role_and_key():
    with pytest.raises(ValueError):
        gateway_server.Scope({"POKEPOD_ROLE": "", "POKEPOD_KEY": "ABC-1"})


def test_initialize_and_list_tools(db):
    g = gw(db)
    init = rpc(g, "initialize")["result"]
    assert init["serverInfo"]["name"] == "pokepod-gateway"
    names = {t["name"] for t in rpc(g, "tools/list")["result"]["tools"]}
    assert {"get_ticket", "move_ticket", "flag_ticket", "run_tests", "commit", "open_pr"} <= names


def test_notifications_get_no_reply(db):
    assert gw(db).handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_get_ticket_is_scoped_to_the_run(db):
    res = call(gw(db), "get_ticket")
    assert res["isError"] is False
    assert json.loads(res["content"][0]["text"])["ticket"]["key"] == "ABC-1"


def test_move_is_checked_against_role(db):
    res = call(gw(db, role="qa"), "move_ticket", {"stage": "in_dev", "reason": "wrong role"})
    assert res["isError"] is True
    res = call(gw(db, role="dev"), "move_ticket", {"stage": "in_dev", "reason": "start"})
    assert res["isError"] is False


def test_open_pr_is_refused(db):
    res = call(gw(db), "open_pr")
    assert res["isError"] is True
    assert "may not open pull requests" in res["content"][0]["text"]


def test_unknown_tool_is_an_error_reply_not_a_crash(db):
    res = call(gw(db), "delete_everything")
    assert res["isError"] is True


def test_serve_round_trip(db):
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    out = io.StringIO()
    gateway_server.serve(io.StringIO("\n".join(json.dumps(m) for m in msgs) + "\n"), out,
                         scope=gateway_server.Scope({"POKEPOD_ROLE": "dev", "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(db)}))
    replies = [json.loads(l) for l in out.getvalue().splitlines()]
    assert [r["id"] for r in replies] == [1, 2]


def test_post_comment_records_on_the_ticket(db):
    res = call(gw(db), "post_comment", {"body": "looks good so far"})
    assert res["isError"] is False
    conn = board_over(db).conn
    assert conn.execute("select count(*) from ticket_comment where ticket_key='ABC-1'").fetchone()[0] == 1


def test_request_changes_sends_ticket_back_to_dev(db):
    with board_over(db) as b:
        b.tickets.move_stage("ABC-1", "pr_open", "dev", "opened pr")
    res = call(gw(db, role="pr_review"), "request_changes", {"reason": "missing test"})
    assert res["isError"] is False
    conn = board_over(db).conn
    assert conn.execute("select stage from ticket where key='ABC-1'").fetchone()[0] == "in_dev"


def test_long_comments_are_refused_with_a_reason(db):
    from pokepod.domain.execution.gateway_rules import MAX_COMMENT
    res = call(gw(db), "post_comment", {"body": "x" * (MAX_COMMENT + 1)})
    assert res["isError"] is True
    assert f"keep it under {MAX_COMMENT}" in res["content"][0]["text"]


def app_gw(db, worktree, app_cmd):
    return gateway_server.Gateway(gateway_server.Scope({
        "POKEPOD_ROLE": "dev", "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(db), "POKEPOD_WORKTREE": str(worktree),
        "POKEPOD_APP_CMD": app_cmd}))


def test_agent_can_start_fetch_and_stop_the_app(db, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("<h1>Login</h1>")
    g = app_gw(db, site, "python3 -m http.server {port} --bind 127.0.0.1")
    try:
        url = json.loads(call(g, "start_app")["content"][0]["text"])["url"]
        assert url.startswith("http://127.0.0.1:")
        out = json.loads(call(g, "fetch_local", {"path": "/index.html"})["content"][0]["text"])
        assert out["status"] == 200 and "<h1>Login</h1>" in out["body"]
    finally:
        call(g, "stop_app")
    assert call(g, "fetch_local", {"path": "/"})["isError"] is True


def test_start_app_needs_a_configured_command(db, tmp_path):
    res = call(app_gw(db, tmp_path, ""), "start_app")
    assert res["isError"] is True


def stray_repo(tmp_path, subject):
    from tests.builders import git
    repo = tmp_path / "r"; repo.mkdir()
    git(["init", "-q", "-b", "main"], repo)
    (repo / "a.txt").write_text("1"); git(["add", "-A"], repo); git(["commit", "-q", "-m", "base"], repo)
    git(["checkout", "-q", "-b", "pp-ABC-1"], repo)
    (repo / "a.txt").write_text("2"); git(["commit", "-qam", subject], repo)
    git(["update-ref", "refs/remotes/origin/main", "main"], repo)
    return repo


def test_pr_review_adds_the_missing_key_itself_to_a_local_branch_and_then_approves(db, tmp_path):
    repo = stray_repo(tmp_path, "chore(deps): remove an unused package")
    res = call(gw(db, role="pr_review", worktree=repo), "approve_ticket")
    assert res["isError"] is False
    from tests.builders import git
    assert git(["log", "-1", "--format=%B"], repo).strip() == "chore: remove an unused package\n\nRefs: ABC-1"


def test_pr_review_will_not_rename_another_tickets_commit_into_this_ones(db, tmp_path):
    repo = stray_repo(tmp_path, "ABC-2: someone else's change")
    res = call(gw(db, role="pr_review", worktree=repo), "approve_ticket")
    text = res["content"][0]["text"]
    assert res["isError"] is True and "not approving" in text and "another ticket" in text and "someone else's change" in text


def test_pr_review_will_not_approve_a_branch_with_stray_commits(db, tmp_path):
    import subprocess as sp
    from tests.builders import git, GIT_ENV
    repo = tmp_path / "r"; repo.mkdir()
    git(["init", "-q", "-b", "main"], repo)
    (repo / "a.txt").write_text("1"); git(["add", "-A"], repo); git(["commit", "-q", "-m", "base"], repo)
    git(["checkout", "-q", "-b", "pp-ABC-1"], repo)
    (repo / "a.txt").write_text("2"); git(["commit", "-qam", "ABC-2: unrelated listing change"], repo)
    git(["update-ref", "refs/remotes/origin/main", "main"], repo)
    g = gw(db, role="pr_review", worktree=repo)
    res = call(g, "approve_ticket")
    assert res["isError"] is True and "not approving" in res["content"][0]["text"]


@pytest.mark.parametrize("path", [
    "/register", "/register/", "/Register", "/register?next=/", "/signup", "/sign-up",
    "/%72egister", "/login/../register", "//register",
])
def test_is_signup_path_catches_sign_up_routes(path):
    assert gateway_server.is_signup_path(path) is True


@pytest.mark.parametrize("path", ["/", "/login", "/search", "/login?next=/register", "/registry"])
def test_is_signup_path_leaves_other_pages_alone(path):
    assert gateway_server.is_signup_path(path) is False


def test_fetch_local_refuses_the_sign_up_page(db, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("<h1>Login</h1>")
    g = app_gw(db, site, "python3 -m http.server {port} --bind 127.0.0.1")
    try:
        call(g, "start_app")
        res = call(g, "fetch_local", {"path": "/register"})
        assert res["isError"] is True
        assert "sign-up pages are not part of QA" in res["content"][0]["text"]
    finally:
        call(g, "stop_app")


def test_runner_headers_name_the_bot_and_send_the_secret_only_to_the_dev_host():
    dev = gateway_server.runner_headers("https://dev.example.com/login", "qa", "s3cret", "dev.example.com")
    assert dev == {"User-Agent": "wf-qa-bot/1.0", "X-Wf-Runner-Secret": "s3cret"}

    prod = gateway_server.runner_headers("https://example.com/login", "qa", "s3cret", "dev.example.com")
    assert prod == {"User-Agent": "wf-qa-bot/1.0"}

    local = gateway_server.runner_headers("http://127.0.0.1:3002/login", "qa", "s3cret", "dev.example.com")
    assert local == {"User-Agent": "wf-qa-bot/1.0"}

    no_secret = gateway_server.runner_headers("https://dev.example.com/login", "dev", "", "dev.example.com")
    assert no_secret == {"User-Agent": "wf-dev-bot/1.0"}

    no_host = gateway_server.runner_headers("https://dev.example.com/login", "dev", "s3cret", "")
    assert "X-Wf-Runner-Secret" not in no_host


def test_scope_reads_the_runner_secret_and_its_host_from_the_environment():
    s = gateway_server.Scope({"POKEPOD_ROLE": "qa", "POKEPOD_KEY": "ABC-1", "POKEPOD_RUNNER_SECRET": "x",
                              "POKEPOD_RUNNER_SECRET_HOST": "dev.example.com"})
    assert s.runner_secret == "x" and s.runner_secret_host == "dev.example.com"


def test_fetch_local_returns_a_whole_stylesheet_not_just_the_first_4000_bytes(db, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    css = "a{color:red}\n" * 1000 + "@media (max-width: 768px) { .site-title { display: block; } }\n"
    (site / "styles.css").write_text(css)
    g = app_gw(db, site, "python3 -m http.server {port} --bind 127.0.0.1")
    try:
        call(g, "start_app")
        out = json.loads(call(g, "fetch_local", {"path": "/styles.css"})["content"][0]["text"])
        assert out["status"] == 200 and "max-width: 768px" in out["body"]
    finally:
        call(g, "stop_app")


def gw_granted(db, tools, role="dev", key="ABC-1"):
    return gateway_server.Gateway(gateway_server.Scope({
        "POKEPOD_ROLE": role, "POKEPOD_KEY": key, "POKEPOD_DB": str(db), "POKEPOD_TOOLS": tools}))


def test_with_grants_the_gateway_lists_only_the_granted_tools(db):
    names = {t["name"] for t in rpc(gw_granted(db, "get_ticket,commit"), "tools/list")["result"]["tools"]}
    assert names == {"get_ticket", "commit"}


def test_a_tool_that_is_not_granted_is_refused_like_any_refusal(db):
    res = call(gw_granted(db, "get_ticket"), "move_ticket", {"stage": "in_dev", "reason": "start"})
    assert res["isError"] is True
    assert "not granted to this agent" in res["content"][0]["text"]
    assert call(gw_granted(db, "get_ticket"), "get_ticket")["isError"] is False


def test_an_empty_grant_list_means_every_tool_as_before(db):
    names = {t["name"] for t in rpc(gw_granted(db, ""), "tools/list")["result"]["tools"]}
    assert {"get_ticket", "move_ticket", "open_pr"} <= names
    assert call(gw_granted(db, ""), "get_ticket")["isError"] is False


def test_without_pokepod_tools_nothing_changes(db):
    names = {t["name"] for t in rpc(gw(db), "tools/list")["result"]["tools"]}
    assert {"get_ticket", "move_ticket", "open_pr"} <= names


# --- the PR agent's tools --------------------------------------------------------------------------------------

PR_TOOLS = ("get_pr_feedback", "reply_to_review", "request_rework", "draft_pull_request")
ITEMS = [{"key": "inline:11", "kind": "inline", "id": 11, "author": "sam", "body": "rename this", "path": "a.py", "line": 4},
         {"key": "comment:21", "kind": "comment", "id": 21, "author": "lee", "body": "what about mobile?"}]


@pytest.fixture
def dispatched(db, tmp_path):
    """ABC-1 is dispatched, its pull request is open, and two reviewer items wait for an answer."""
    from pokepod.bootstrap import Container
    from pokepod.domain.delivery import review
    from tests.builders import set_stage
    with board_over(db) as b:
        set_stage(b.conn, "ABC-1", "dispatched")
    with Container(db, tmp_path / "workflow.json").session() as s:
        s.tickets.record_note("ABC-1", "harness", "pr", "https://github.com/acme/app/pull/7")
        s.tickets.record_note("ABC-1", "harness", review.ITEMS, review.encode(ITEMS))
    return db


@pytest.mark.parametrize("tool", PR_TOOLS)
@pytest.mark.parametrize("role", ["dev", "qa", "pr_review", "triage"])
def test_only_the_pr_agent_may_work_with_the_pull_request(dispatched, role, tool):
    res = call(gw(dispatched, role=role), tool, {"item": "inline:11", "body": "x", "summary": "x", "items": ["inline:11"], "title": "t"})
    assert res["isError"] is True and "only the PR agent" in res["content"][0]["text"]


def test_the_pr_agent_reads_what_reviewers_are_waiting_on(dispatched):
    out = json.loads(call(gw(dispatched, role="pr_agent"), "get_pr_feedback")["content"][0]["text"])
    assert out["pull_request"].endswith("/pull/7") and [i["key"] for i in out["items"]] == ["inline:11", "comment:21"]


def test_the_pr_agent_turns_feedback_into_rework_and_the_ticket_returns_to_refinement(dispatched):
    g = gw(dispatched, role="pr_agent")
    res = call(g, "request_rework", {"summary": "rename the helper", "items": ["inline:11"]})
    assert res["isError"] is False
    assert json.loads(call(gw(dispatched, role="pr_agent"), "get_ticket")["content"][0]["text"])["ticket"]["stage"] == "in_refinement"
    again = call(gw(dispatched, role="pr_agent"), "get_pr_feedback")
    assert [i["key"] for i in json.loads(again["content"][0]["text"])["items"]] == ["comment:21"]


def test_the_pr_agent_cannot_move_a_ticket_anywhere_else(dispatched):
    for stage in ("done", "in_dev", "ready_to_dispatch", "ready_for_dev"):
        res = call(gw(dispatched, role="pr_agent"), "move_ticket", {"stage": stage, "reason": "x"})
        assert res["isError"] is True, stage


def test_the_pr_agent_gets_no_tool_to_open_push_merge_edit_or_commit():
    from pokepod_claude_code.runner import PROFILES
    allowed = set(PROFILES["pr_agent"]["allowed_tools"])
    for banned in ("Edit", "Write", "mcp__gateway__commit", "mcp__gateway__run_tests", "mcp__gateway__open_pr",
                   "mcp__gateway__approve_ticket", "mcp__gateway__start_app"):
        assert banned not in allowed, banned
    assert PROFILES["pr_agent"]["builtin_tools"] == ["Read", "Glob", "Grep"]


def test_every_gateway_tool_a_profile_names_exists():
    from pokepod_claude_code.runner import PROFILES
    offered = {t["name"] for t in gateway_server.TOOLS}
    for role, spec in PROFILES.items():
        for tool in spec["allowed_tools"]:
            if tool.startswith("mcp__gateway__"):
                assert tool.removeprefix("mcp__gateway__") in offered, (role, tool)


# --- a pull request that ended stops the run that is still going ------------------------------------------------------

@pytest.mark.parametrize("outcome", ["merged", "closed"])
def test_every_tool_is_refused_once_the_pull_request_ended(dispatched, tmp_path, outcome):
    from pokepod.bootstrap import Container
    from pokepod.domain.delivery import review
    with Container(dispatched, tmp_path / "workflow.json").session() as s:
        s.tickets.record_note("ABC-1", "harness", review.ENDED, outcome)
    for role, tool, args in (("dev", "get_ticket", {}), ("dev", "commit", {"message": "x"}),
                             ("pr_agent", "get_pr_feedback", {}), ("qa", "approve_ticket", {})):
        res = call(gw(dispatched, role=role), tool, args)
        assert res["isError"] is True and f"was {outcome}" in res["content"][0]["text"] and "Stop" in res["content"][0]["text"], tool


def test_a_reopened_pull_request_lets_the_tools_work_again(dispatched, tmp_path):
    from pokepod.bootstrap import Container
    from pokepod.domain.delivery import review
    with Container(dispatched, tmp_path / "workflow.json").session() as s:
        s.tickets.record_note("ABC-1", "harness", review.ENDED, "closed")
        s.tickets.record_note("ABC-1", "harness", review.ENDED, "open")
    assert call(gw(dispatched, role="dev"), "get_ticket")["isError"] is False


def test_only_dev_has_the_rewrite_tools_and_no_role_has_a_shell():
    from pokepod_claude_code.runner import PROFILES
    for role, spec in PROFILES.items():
        names = set(spec["allowed_tools"])
        assert ("mcp__gateway__reword_commit" in names) == (role == "dev"), role
        assert ("mcp__gateway__squash_branch" in names) == (role == "dev"), role
        assert "Bash" not in names, role  # never an unscoped shell
        # "naked" (paired runs: plain Claude Code) has the Bash tool, allowed only for the rules listed beside it
        assert "Bash" not in spec["builtin_tools"] or role == "naked", role
    offered = {t["name"] for t in gateway_server.TOOLS}
    assert {"reword_commit", "squash_branch"} <= offered and "force_push" not in offered


def test_the_gateway_refuses_a_rewrite_from_any_other_role(db, tmp_path):
    repo = stray_repo(tmp_path, "ABC-1: a change")
    for role in ("qa", "pr_review", "staff"):
        res = call(gw(db, role=role, worktree=repo), "reword_commit", {"message": "x"})
        assert res["isError"] is True and "only the dev agent" in res["content"][0]["text"], role
    res = call(gw(db, role="dev", worktree=repo), "reword_commit", {"message": "a better message"})
    assert res["isError"] is False
    from tests.builders import git
    assert git(["log", "-1", "--format=%B"], repo).strip() == "chore: a better message\n\nRefs: ABC-1"


# --- read-only git history ------------------------------------------------------------------------------------------------

HISTORY_TOOLS = ("git_log", "git_blame", "git_show", "git_branch_commits")
HISTORY_ROLES = {"staff", "dev", "performance", "qa", "pr_review", "perf_review", "pr_agent", "triage", "qa_planner", "retro"}


def test_the_history_tools_are_granted_to_the_listed_roles_and_not_to_product():
    from pokepod_claude_code.runner import PROFILES
    for role, spec in PROFILES.items():
        names = set(spec["allowed_tools"])
        for tool in HISTORY_TOOLS:
            assert (f"mcp__gateway__{tool}" in names) == (role in HISTORY_ROLES), (role, tool)
    assert "product" in PROFILES and set(HISTORY_ROLES) <= set(PROFILES)


def test_the_gateway_serves_history_from_the_worktree(db, tmp_path):
    repo = stray_repo(tmp_path, "ABC-1: a change")
    g = gw(db, role="staff", worktree=repo)
    log = json.loads(call(g, "git_log", {"n": 5})["content"][0]["text"])
    assert "ABC-1: a change" in log["text"]
    assert "ABC-1: a change" in json.loads(call(g, "git_branch_commits")["content"][0]["text"])["text"]
    blame = json.loads(call(g, "git_blame", {"path": "a.txt"})["content"][0]["text"])
    assert "a change" in blame["text"]
    shown = json.loads(call(g, "git_show", {"commit": "HEAD"})["content"][0]["text"])
    assert "+2" in shown["text"]
    bad = call(g, "git_show", {"commit": "--output=/tmp/x"})
    assert bad["isError"] is True and "start with" in bad["content"][0]["text"]
