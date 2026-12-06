"""Dispatching: the pull request goes out only when the person asks, and the pod never merges it."""
import pytest

from tests.fakes import MemoryBoardQueries, MemoryBoardState, MemoryBoardUnitOfWork
from pokepod.application.board.tickets import TicketCommands
from pokepod.bootstrap import build_event_bus
from pokepod.application.delivery.publish import PublishBlocked, PublishService, PublishTarget

SHA = "f" * 40


class Forge:
    name = "github"

    def __init__(self):
        self.opened, self.bases, self.retargeted = [], [], []

    def open_pr(self, repo, branch, title, body, base="main"):
        self.opened.append((repo, branch, title)); self.bases.append(base); return "https://h/p/1"

    def retarget_pr(self, url, base):
        self.retargeted.append((url, base)); return True


@pytest.fixture
def board_parts():
    state = MemoryBoardState()
    state.add_ticket("K-1", "merged", summary="add search")
    commands = TicketCommands(lambda: MemoryBoardUnitOfWork(state), lambda: 9.0, build_event_bus())
    return state, commands


class Workspace:
    def __init__(self, remote="git@h:o/r.git", push=(True, ""), conflicts=()):
        self.remote, self.push, self.pushed, self.conflicts = remote, push, [], list(conflicts)

    def bring_up_to_date(self, key): return self.conflicts

    def remote_url(self): return self.remote
    def push_branch(self, key): self.pushed.append(key); return self.push
    def branch_head(self, key): return "h" * 40
    def stray_commits(self, key): return True, []


class Prs:
    def __init__(self, merged=False):
        self.merged = merged

    def status(self, url):
        return {"ok": True, "merged": self.merged, "state": "OPEN", "checks": "passed"}


def publisher(state, commands, forge, workspace=None, hosted=True, prs=None):
    ws = workspace or Workspace()
    commands.record_note("K-1", "harness", "ppdev", "ok:" + "h" * 40)
    return PublishService(commands=commands, queries=MemoryBoardQueries(state), workspace=ws,
                          target=PublishTarget(forge, "o/r", hosted), pull_requests=prs or Prs())


def test_a_pull_request_needs_qa_a_confirm_a_remote_and_a_push(board_parts):
    state, commands = board_parts
    forge = Forge()
    state.tickets["K-1"].stage = "in_dev"
    with pytest.raises(PublishBlocked, match="must pass QA and the pp-dev check first"):
        publisher(state, commands, forge).open_pull_request("K-1", confirm=True)
    state.tickets["K-1"].stage = "ready_to_dispatch"
    with pytest.raises(PublishBlocked, match="explicit confirm"):
        publisher(state, commands, forge).open_pull_request("K-1", confirm=False)
    with pytest.raises(PublishBlocked, match="no origin remote"):
        publisher(state, commands, forge, Workspace(remote=None)).open_pull_request("K-1", confirm=True)
    with pytest.raises(PublishBlocked, match="could not push pp-K-1: denied"):
        publisher(state, commands, forge, Workspace(push=(False, "denied"))).open_pull_request("K-1", confirm=True)
    with pytest.raises(PublishBlocked, match="no ticket K-9"):
        publisher(state, commands, forge).open_pull_request("K-9", confirm=True)
    assert forge.opened == []


def test_dispatching_opens_the_pr_records_it_and_waits_for_the_org(board_parts):
    state, commands = board_parts
    forge = Forge()
    state.tickets["K-1"].stage = "ready_to_dispatch"
    url = publisher(state, commands, forge).open_pull_request("K-1", confirm=True)
    assert forge.opened == [("o/r", "pp-K-1", "K-1: add search")]
    assert commands.last_note("K-1", "pr") == url == "https://h/p/1"
    assert state.tickets["K-1"].stage == "dispatched"


def test_a_branch_that_conflicts_with_main_goes_back_to_dev_unpushed(board_parts):
    state, commands = board_parts
    forge, workspace = Forge(), Workspace(conflicts=["a.py"])
    state.tickets["K-1"].stage = "ready_to_dispatch"
    with pytest.raises(PublishBlocked, match="sent back to dev"):
        publisher(state, commands, forge, workspace).open_pull_request("K-1", confirm=True)
    assert workspace.pushed == [] and forge.opened == [] and state.tickets["K-1"].stage == "in_dev"
    assert "a.py" in state.comments[-1]["body"]


def test_a_commit_that_has_not_passed_in_pp_dev_is_not_dispatched(board_parts):
    state, commands = board_parts
    forge, workspace = Forge(), Workspace()
    state.tickets["K-1"].stage = "ready_to_dispatch"
    svc = publisher(state, commands, forge, workspace)
    commands.record_note("K-1", "harness", "ppdev", "ok:" + "0" * 40)  # an older commit passed
    with pytest.raises(PublishBlocked, match="has not passed in pp-dev"):
        svc.open_pull_request("K-1", confirm=True)
    assert workspace.pushed == [] and forge.opened == []


def test_a_local_repo_is_never_pushed_even_when_asked_by_hand(board_parts):
    state, commands = board_parts
    forge, workspace = Forge(), Workspace()
    state.tickets["K-1"].stage = "ready_to_dispatch"
    with pytest.raises(PublishBlocked, match="local only"):
        publisher(state, commands, forge, workspace, hosted=False).open_pull_request("K-1", confirm=True)
    assert workspace.pushed == [] and forge.opened == []


def test_a_pull_request_the_org_merged_makes_the_ticket_done(board_parts):
    state, commands = board_parts
    state.tickets["K-1"].stage = "ready_to_dispatch"
    svc = publisher(state, commands, Forge())
    svc.open_pull_request("K-1", confirm=True)
    assert publisher(state, commands, Forge()).mark_merged() == [] and state.tickets["K-1"].stage == "dispatched"
    assert publisher(state, commands, Forge(), prs=Prs(merged=True)).mark_merged() == ["K-1"]
    assert state.tickets["K-1"].stage == "done"


def stacked(state, commands):
    state.add_ticket("K-2", "ready_to_dispatch", summary="two")
    commands.record_note("K-2", "harness", "stack", "K-1")
    commands.record_note("K-2", "harness", "ppdev", "ok:" + "h" * 40)


def test_a_stacked_ticket_waits_for_its_parent_pull_request_then_targets_the_parents_branch(board_parts):
    state, commands = board_parts
    state.tickets["K-1"].stage = "ready_to_dispatch"
    stacked(state, commands)
    forge = Forge()
    with pytest.raises(PublishBlocked, match="stacked on K-1: dispatch K-1 first"):
        publisher(state, commands, forge).open_pull_request("K-2", confirm=True)
    publisher(state, commands, forge).open_pull_request("K-1", confirm=True)
    publisher(state, commands, forge).open_pull_request("K-2", confirm=True)
    assert forge.bases == ["main", "pp-K-1"]


def test_once_the_parent_is_merged_the_stacked_pull_request_can_be_retargeted_to_main(board_parts):
    state, commands = board_parts
    state.tickets["K-1"].stage = "ready_to_dispatch"
    stacked(state, commands)
    forge = Forge()
    publisher(state, commands, forge).open_pull_request("K-1", confirm=True)
    publisher(state, commands, forge).open_pull_request("K-2", confirm=True)
    svc = publisher(state, commands, forge)
    assert svc.stacked_on("K-2") == "K-1" and not svc.needs_retarget("K-2")
    state.tickets["K-1"].stage = "done"
    assert svc.stacked_on("K-2") is None and svc.needs_retarget("K-2")
    with pytest.raises(PublishBlocked, match="confirm"):
        svc.retarget("K-2", confirm=False)
    svc.retarget("K-2", confirm=True)
    assert forge.retargeted == [("https://h/p/1", "main")] and not svc.needs_retarget("K-2")
