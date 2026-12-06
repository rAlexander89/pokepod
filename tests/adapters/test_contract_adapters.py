"""The contract adapters do what their contracts say, against the real board and fakes for the outside world."""

import subprocess
from pathlib import Path

import pytest

from tests.builders import payload, sync, ticket
from pokepod import plugin_api as api
from pokepod.adapters.contracts.items import BoardItemSource
from pokepod.adapters.contracts.models import ModelPortRunner
from pokepod.adapters.contracts.source_control import ForgeSourceControl
from pokepod.adapters.contracts.workspace import GitWorkspaceAdapter
from pokepod_github.forge import GitHub
from pokepod.adapters.persistence.sqlite.board import SqliteOutboxQueue, SqliteTicketRepository
from pokepod.adapters.persistence.sqlite.board_queries import SqliteBoardQueries
from pokepod.domain.execution.model import ModelError
from pokepod.domain.execution.model import ModelResponse as DomainResponse


# --- ItemSource over the board -----------------------------------------------------------

@pytest.fixture
def items(conn):
    sync(conn, payload(tickets=[ticket("ABC-1", status="Ready for dev"), ticket("ABC-2", status="In progress")]))
    return BoardItemSource(SqliteTicketRepository(conn), SqliteBoardQueries(conn), SqliteOutboxQueue(conn),
                           clock=lambda: 1_000.0, actor="pokepod")


def ref(key, workflow="default"):
    return api.ItemRef(workflow_id=workflow, key=key)


def test_list_items_returns_the_active_board_as_items(items):
    keys = {i.ref.key for i in items.list_items("default", {})}
    assert keys == {"ABC-1", "ABC-2"}


def test_another_workflow_has_no_items_yet(items):
    assert items.list_items("payments", {}) == []
    assert items.get_item(ref("ABC-1", workflow="payments")) is None


def test_filters_are_refused_rather_than_ignored(items):
    with pytest.raises(api.ContractError):
        items.list_items("default", {"state": "Done"})


def test_get_item_reports_title_and_state(items):
    item = items.get_item(ref("ABC-1"))
    assert item.title and item.ref == ref("ABC-1")
    assert item.fields["jira_status"] == "Ready for dev"


def test_set_state_queues_a_transition_for_the_tracker(items, conn):
    items.set_state(ref("ABC-1"), "in_dev")
    row = conn.execute("select ticket_key, target_stage, actor, status from outbox where ticket_key = 'ABC-1'").fetchone()
    assert tuple(row) == ("ABC-1", "in_dev", "pokepod", "pending")


def test_comment_returns_an_id_and_stores_the_comment(items, conn):
    comment_id = items.comment(ref("ABC-1"), "looks good")
    assert int(comment_id) > 0
    assert conn.execute("select body from ticket_comment where id = ?", (comment_id,)).fetchone()[0] == "looks good"


def test_link_records_the_block(items, conn):
    items.link(ref("ABC-1"), ref("ABC-2"))
    assert conn.execute("select count(*) from ticket_link where ticket_key = 'ABC-1' and other_key = 'ABC-2'").fetchone()[0] == 1


def test_an_unknown_item_is_refused(items):
    with pytest.raises(api.ContractError, match="no item NOPE-1"):
        items.set_state(ref("NOPE-1"), "in_dev")


# --- SourceControl over a forge -----------------------------------------------------------

class FakeForge:
    def __init__(self, status=None, merged_ok=True, open_error=None):
        self.calls = []
        self.status = status if status is not None else {"ok": True, "state": "OPEN", "merged": False,
                                                          "checks": "passed"}
        self.merged_ok = merged_ok
        self.open_error = open_error

    def open_pr(self, repo, branch, title, body, base="main"):
        self.calls.append(("open_pr", repo, branch, base))
        if self.open_error:
            raise RuntimeError(self.open_error)
        return "https://example.test/pr/7"

    def pr_status(self, url):
        self.calls.append(("pr_status", url))
        return self.status

    def merge_pr(self, url):
        self.calls.append(("merge_pr", url))
        return self.merged_ok

    def runs(self, repo, branch):
        return [{"id": "9", "sha": "x", "name": "ci", "status": "completed", "conclusion": "success",
                 "url": "https://example.test/run/9"}]


def test_open_change_passes_the_base_branch_and_returns_a_change():
    forge = FakeForge()
    change = ForgeSourceControl(forge).open_change("org/repo", "pokepod/ABC-1", "release", "T", "B")
    assert forge.calls == [("open_pr", "org/repo", "pokepod/ABC-1", "release")]
    assert change == api.Change(repo="org/repo", ref="https://example.test/pr/7", url="https://example.test/pr/7")


def test_a_forge_refusal_becomes_a_contract_error():
    with pytest.raises(api.ContractError, match="boom"):
        ForgeSourceControl(FakeForge(open_error="boom")).open_change("r", "h", "main", "t", "b")


@pytest.mark.parametrize("status,expected", [
    ({"ok": True, "state": "OPEN", "merged": False, "checks": "passed"}, ("open", True)),
    ({"ok": True, "state": "OPEN", "merged": False, "checks": "failed"}, ("open", False)),
    ({"ok": True, "state": "OPEN", "merged": False, "checks": "pending"}, ("open", None)),
    ({"ok": True, "state": "MERGED", "merged": True, "checks": "passed"}, ("merged", True)),
    ({"ok": True, "state": "CLOSED", "merged": False, "checks": "none"}, ("closed", None)),
])
def test_change_status_maps_state_and_checks(status, expected):
    result = ForgeSourceControl(FakeForge(status=status)).change_status(api.Change("r", "1", "u"))
    assert (result.state, result.checks_passed) == expected
    assert result.approved is None  # the forge does not report approvals


def test_a_failed_status_read_is_retryable():
    with pytest.raises(api.ContractError) as info:
        ForgeSourceControl(FakeForge(status={"ok": False, "error": "timeout"})).change_status(api.Change("r", "1", "u"))
    assert info.value.retryable and "timeout" in info.value.message


def test_merge_and_runs_map_through():
    forge = FakeForge()
    adapter = ForgeSourceControl(forge)
    assert adapter.merge(api.Change("r", "1", "https://example.test/pr/7")) is True
    run = adapter.runs("org/repo", "pokepod/ABC-1")[0]
    assert run == api.RunRecord(id="9", name="ci", status="completed", conclusion="success",
                                url="https://example.test/run/9")


def test_github_open_pr_puts_the_base_in_the_command():
    seen = []

    def runner(argv, cwd):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="https://example.test/pr/1\n", stderr="")

    GitHub(runner=runner).open_pr("org/repo", "pokepod/x", "t", "b", base="release")
    assert seen[0][seen[0].index("--base") + 1] == "release"


# --- Workspace over git worktrees -------------------------------------------------------------

class FakeWorkspace:
    def ensure_worktree(self, key):
        return Path("/work") / key

    def worktree_head(self, key):
        return "abc123"

    def diff_text(self, key):
        return "diff"

    def push_branch(self, key):
        return False, "rejected: non-fast-forward"


def test_workspace_adapter_maps_paths_and_push_results():
    adapter = GitWorkspaceAdapter(FakeWorkspace())
    ref_ = ref("ABC-1")
    assert adapter.prepare(ref_) == Path("/work/ABC-1")
    assert adapter.head(ref_) == "abc123" and adapter.diff(ref_) == "diff"
    push = adapter.push(ref_)
    assert push == api.PushResult(ok=False, message="rejected: non-fast-forward")


# --- ModelRunner over the model port --------------------------------------------------------

class FakeModel:
    name = "claude-code"

    def __init__(self, error=None):
        self.seen = None
        self.error = error

    def complete(self, request):
        self.seen = request
        if self.error:
            raise self.error
        return DomainResponse(text="hi", model="m-1", input_tokens=3, output_tokens=5)


def test_model_runner_translates_the_request_and_the_usage():
    model = FakeModel()
    request = api.ModelRequest(system="be brief", messages=(api.Message("user", "ping"),), max_tokens=64)
    response = ModelPortRunner(model).complete(request)
    assert model.seen.system == "be brief" and model.seen.max_tokens == 64
    assert model.seen.messages[0].content == "ping"
    assert response.text == "hi"
    assert response.usage == api.Usage(provider="claude-code", model="m-1", input_tokens=3, output_tokens=5)


def test_a_per_request_model_is_refused_until_it_is_supported():
    request = api.ModelRequest(system="s", messages=(), model="other")
    with pytest.raises(api.ContractError, match="per request"):
        ModelPortRunner(FakeModel()).complete(request)


def test_a_model_error_becomes_a_contract_error():
    with pytest.raises(api.ContractError, match="no key"):
        ModelPortRunner(FakeModel(error=ModelError("no key"))).complete(api.ModelRequest(system="s", messages=()))
