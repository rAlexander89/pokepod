"""Dispatching: the pull request goes out only when the person asks, and the pod never merges it."""
import pytest

from tests.fakes import MemoryBoardQueries, MemoryBoardState, MemoryBoardUnitOfWork
from pokepod.application.board.tickets import TicketCommands
from pokepod.bootstrap import build_event_bus
from pokepod.application.delivery.publish import PublishBlocked, PublishService, PublishTarget

SHA = "f" * 40


class Forge:
    name = "github"

    def __init__(self, reviewers=True, comment_ok=True):
        self.opened, self.bases, self.retargeted, self.comments, self.asked = [], [], [], [], []
        self.bodies = []
        self.reviewers, self.comment_ok = reviewers, comment_ok

    def comment_pr(self, url, body):
        self.comments.append((url, body)); return self.comment_ok

    def rerequest_review(self, url):
        self.asked.append(url); return self.reviewers

    def open_pr(self, repo, branch, title, body, base="main"):
        self.opened.append((repo, branch, title)); self.bases.append(base); self.bodies.append(body); return "https://h/p/1"

    def retarget_pr(self, url, base):
        self.retargeted.append((url, base)); return True


@pytest.fixture
def board_parts():
    state = MemoryBoardState()
    state.add_ticket("K-1", "merged", summary="add search")
    commands = TicketCommands(lambda: MemoryBoardUnitOfWork(state), lambda: 9.0, build_event_bus())
    return state, commands


class Workspace:
    def base_branch(self):
        return "main"

    def __init__(self, remote="git@h:o/r.git", push=(True, ""), conflicts=(), merged=True):
        self.remote, self.push, self.pushed, self.conflicts = remote, push, [], list(conflicts)
        self.merged = merged

    def update_from_main(self, key): return self.merged or bool(self.conflicts), self.conflicts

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
    with pytest.raises(PublishBlocked, match="must pass QA and its PokeRun first"):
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
    with pytest.raises(PublishBlocked, match="has not passed its PokeRun"):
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
    assert publisher(state, commands, Forge()).settle() == [] and state.tickets["K-1"].stage == "dispatched"
    assert publisher(state, commands, Forge(), prs=Prs(merged=True)).settle() == [("K-1", "merged")]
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


# --- a pull request that is already open gets the new commits, not a second pull request ----------------------------

class Open(Prs):
    def __init__(self, state="OPEN"):
        super().__init__()
        self.state = state

    def status(self, url):
        return {"ok": True, "merged": False, "state": self.state}


def second_round(board_parts, forge=None, workspace=None, prs=None):
    state, commands = board_parts
    forge = forge or Forge()
    state.tickets["K-1"].stage = "ready_to_dispatch"
    commands.record_note("K-1", "harness", "pr", "https://h/p/1")
    workspace = workspace or Workspace()
    return forge, workspace, publisher(state, commands, forge, workspace, prs=prs or Open()), state, commands


def test_a_ticket_with_an_open_pull_request_pushes_to_it_and_asks_the_reviewers_to_look_again(board_parts):
    forge, ws, svc, state, commands = second_round(board_parts)
    assert svc.open_pull_request("K-1", confirm=True) == "https://h/p/1"
    assert forge.opened == [] and ws.pushed == ["K-1"]  # no second pull request
    assert forge.asked == ["https://h/p/1"] and "pushed" in forge.comments[0][1].lower()
    assert commands.last_note("K-1", "pushed") == "h" * 40
    assert state.tickets["K-1"].stage == "dispatched" and commands.last_note("K-1", "pr") == "https://h/p/1"


def test_when_nobody_can_be_asked_the_push_still_lands_and_the_ticket_says_so(board_parts):
    forge, ws, svc, state, commands = second_round(board_parts, forge=Forge(reviewers=False, comment_ok=False))
    svc.open_pull_request("K-1", confirm=True)
    bodies = [c["body"] for c in state.comments]
    assert state.tickets["K-1"].stage == "dispatched" and ws.pushed == ["K-1"]
    assert any("comment on it could not be posted" in b for b in bodies) and any("Nobody could be asked" in b for b in bodies)


@pytest.mark.parametrize("pr_state", ["CLOSED", "MERGED"])
def test_a_pull_request_that_is_no_longer_open_is_not_pushed_to(board_parts, pr_state):
    forge, ws, svc, state, commands = second_round(board_parts, prs=Open(pr_state))
    with pytest.raises(PublishBlocked, match="is not open"):
        svc.open_pull_request("K-1", confirm=True)
    assert ws.pushed == [] and state.tickets["K-1"].stage == "ready_to_dispatch"


def test_a_follow_up_conflicting_with_main_goes_back_to_dev_unpushed(board_parts):
    forge, ws, svc, state, commands = second_round(board_parts, workspace=Workspace(conflicts=["a.py"]))
    with pytest.raises(PublishBlocked, match="sent back to dev"):
        svc.open_pull_request("K-1", confirm=True)
    assert ws.pushed == [] and state.tickets["K-1"].stage == "in_dev"


def test_a_follow_up_needs_the_commit_to_have_passed_in_pp_dev_and_a_confirm(board_parts):
    forge, ws, svc, state, commands = second_round(board_parts)
    with pytest.raises(PublishBlocked, match="explicit confirm"):
        svc.open_pull_request("K-1", confirm=False)
    commands.record_note("K-1", "harness", "ppdev", "ok:" + "0" * 40)
    with pytest.raises(PublishBlocked, match="has not passed its PokeRun"):
        svc.open_pull_request("K-1", confirm=True)
    assert ws.pushed == []


def test_the_tickets_waiting_to_push_are_those_with_an_open_pull_request_and_no_flag(board_parts):
    forge, ws, svc, state, commands = second_round(board_parts)
    state.add_ticket("K-2", "ready_to_dispatch")                       # never dispatched: the person's button
    state.add_ticket("K-3", "ready_to_dispatch", flags=["needs-human"])
    commands.record_note("K-3", "harness", "pr", "https://h/p/3")      # flagged: held
    assert svc.awaiting_update() == ["K-1"]


def test_the_description_the_pr_agent_wrote_for_this_commit_is_what_the_pull_request_opens_with(board_parts):
    from pokepod.domain.delivery import review
    state, commands = board_parts
    forge = Forge()
    state.tickets["K-1"].stage = "ready_to_dispatch"
    svc = publisher(state, commands, forge)
    commands.record_note("K-1", "pr_agent", review.DRAFT, review.draft_note("h" * 40, "K-1: Search by title", "Adds title search."))
    svc.open_pull_request("K-1", confirm=True)
    assert forge.opened[0][2] == "K-1: Search by title"
    assert forge.bodies[0].startswith("Adds title search.") and "Generated with [Claude Code]" in forge.bodies[0]


def test_a_draft_for_another_commit_is_not_used(board_parts):
    from pokepod.domain.delivery import review
    state, commands = board_parts
    forge = Forge()
    state.tickets["K-1"].stage = "ready_to_dispatch"
    svc = publisher(state, commands, forge)
    commands.record_note("K-1", "pr_agent", review.DRAFT, review.draft_note("old" * 13, "stale title", "stale"))
    svc.open_pull_request("K-1", confirm=True)
    assert forge.opened[0][2] == "K-1: add search" and "Passed internal review and QA." in forge.bodies[0]


# --- an open pull request that is behind main or conflicts with it ---------------------------------------------------

def behind(board_parts, merge_state="BEHIND", **kw):
    from pokepod.domain.delivery import review
    state, commands = board_parts
    forge = Forge()
    state.tickets["K-1"].stage = "dispatched"
    commands.record_note("K-1", "harness", "pr", "https://h/p/1")
    commands.record_note("K-1", "harness", review.STATE, review.encode({"state": "OPEN", "merge_state": merge_state}))
    ws = Workspace(**kw)
    return forge, ws, publisher(state, commands, forge, ws), state, commands


@pytest.mark.parametrize("merge_state", ["BEHIND", "DIRTY"])
def test_a_pull_request_behind_main_gets_main_merged_in_and_pushed(board_parts, merge_state):
    forge, ws, svc, state, commands = behind(board_parts, merge_state)
    assert svc.refreshable() == ["K-1"]
    svc.keep_current("K-1", confirm=True)
    assert ws.pushed == ["K-1"] and "Merged the latest main" in forge.comments[0][1]
    assert commands.last_note("K-1", "refreshed") == "h" * 40 and state.tickets["K-1"].stage == "dispatched"


def test_a_pull_request_that_is_not_behind_is_left_alone(board_parts):
    forge, ws, svc, state, commands = behind(board_parts, "CLEAN")
    assert svc.refreshable() == []
    with pytest.raises(PublishBlocked, match="nothing to update"):
        svc.keep_current("K-1", confirm=True)


def test_a_conflict_with_main_sends_the_ticket_back_to_dev_and_pushes_nothing(board_parts):
    forge, ws, svc, state, commands = behind(board_parts, "DIRTY", conflicts=["a.py"])
    with pytest.raises(PublishBlocked, match="sent back to dev"):
        svc.keep_current("K-1", confirm=True)
    assert ws.pushed == [] and state.tickets["K-1"].stage == "in_dev" and "a.py" in state.comments[-1]["body"]


def test_when_main_was_already_merged_nothing_new_is_pushed(board_parts):
    forge, ws, svc, state, commands = behind(board_parts, merged=False)
    svc.keep_current("K-1", confirm=True)
    assert ws.pushed == [] and forge.comments == []


def test_updating_the_branch_needs_a_confirm_a_push_that_works_and_no_flag(board_parts):
    forge, ws, svc, state, commands = behind(board_parts, push=(False, "denied"))
    with pytest.raises(PublishBlocked, match="explicit confirm"):
        svc.keep_current("K-1", confirm=False)
    with pytest.raises(PublishBlocked, match="could not push pp-K-1: denied"):
        svc.keep_current("K-1", confirm=True)
    state.tickets["K-1"].flags = ["needs-human"]
    assert svc.refreshable() == []


# --- the pull request ended: work stops at once and the ticket is dealt with -------------------------------------------

class Ended(Prs):
    def __init__(self, merged=False, state="OPEN"):
        super().__init__(merged)
        self.state = state

    def status(self, url):
        return {"ok": True, "merged": self.merged, "state": "MERGED" if self.merged else self.state}


def with_pr(board_parts, stage, prs, stopped=None, flags=()):
    from pokepod.domain.delivery import review
    state, commands = board_parts
    state.tickets["K-1"].stage = stage
    state.tickets["K-1"].flags = list(flags)
    commands.record_note("K-1", "harness", "pr", "https://h/p/1")
    commands.record_note("K-1", "pr_agent", review.REPLIES, review.encode([{"item": "x", "body": "draft"}]))
    svc = PublishService(commands=commands, queries=MemoryBoardQueries(state), workspace=Workspace(), target=PublishTarget(Forge(), "o/r"),
                         pull_requests=prs, stop_runs=lambda key: (stopped.append(key) or [41, 42]) if stopped is not None else [])
    return svc, state, commands


@pytest.mark.parametrize("stage", ["dispatched", "in_refinement", "ready_for_dev", "in_dev", "pr_open", "ready_for_perf_review",
                                   "ready_for_qa", "qa_approved", "ready_to_dispatch"])
def test_a_merged_pull_request_finishes_the_ticket_from_wherever_it_was(board_parts, stage):
    stopped = []
    svc, state, commands = with_pr(board_parts, stage, Ended(merged=True), stopped)
    assert svc.settle() == [("K-1", "merged")]
    assert state.tickets["K-1"].stage == "done" and stopped == ["K-1"]
    note = [c["body"] for c in state.comments][-1]
    assert "merged the pull request" in note and "2 agent run(s) were stopped" in note
    assert ("work in progress was stopped and dropped" in note) == (stage != "dispatched")
    from pokepod.domain.delivery import review
    assert commands.last_note("K-1", review.ENDED) == "merged" and review.drafts(commands.last_note("K-1", review.REPLIES)) == []


def test_a_closed_pull_request_stops_the_work_and_flags_the_ticket_for_a_person(board_parts):
    stopped = []
    svc, state, commands = with_pr(board_parts, "in_dev", Ended(state="CLOSED"), stopped)
    assert svc.settle() == [("K-1", "closed")]
    assert state.tickets["K-1"].stage == "in_dev" and state.tickets["K-1"].flags == ["needs-human"] and stopped == ["K-1"]
    assert "was closed without merging" in state.comments[-1]["body"] and "reopen" in state.comments[-1]["body"]
    from pokepod.domain.delivery import review
    assert commands.last_note("K-1", review.ENDED) == "closed"


def test_an_ended_pull_request_is_dealt_with_once(board_parts):
    stopped = []
    svc, state, commands = with_pr(board_parts, "in_dev", Ended(state="CLOSED"), stopped)
    svc.settle()
    assert svc.settle() == [] and stopped == ["K-1"] and len(state.comments) == 1


def test_a_reopened_pull_request_is_noted_and_the_person_clears_the_flag(board_parts):
    svc, state, commands = with_pr(board_parts, "in_dev", Ended(state="CLOSED"))
    svc.settle()
    svc._prs = Ended(state="OPEN")
    assert svc.settle() == [("K-1", "reopened")]
    from pokepod.domain.delivery import review
    assert commands.last_note("K-1", review.ENDED) == "open" and not review.ended(commands.last_note("K-1", review.ENDED))
    assert "Clear the flag" in state.comments[-1]["body"] and svc.settle() == []
    svc._prs = Ended(state="CLOSED")
    assert svc.settle() == [("K-1", "closed")]  # and if it is closed again, it ends again


def test_an_open_pull_request_a_ticket_with_none_and_a_done_ticket_are_left_alone(board_parts):
    svc, state, commands = with_pr(board_parts, "in_dev", Ended())
    state.add_ticket("K-2", "in_dev")
    state.add_ticket("K-3", "done")
    commands.record_note("K-3", "harness", "pr", "https://h/p/3")
    assert svc.settle() == [] and state.tickets["K-1"].stage == "in_dev"


def test_settling_asks_the_forge_now_not_for_a_cached_answer(board_parts):
    class Prs2(Ended):
        def status(self, url):
            return {"ok": True, "merged": False, "state": "OPEN"}   # the cached, stale answer

        def status_now(self, url):
            return {"ok": True, "merged": True, "state": "MERGED"}

    svc, state, commands = with_pr(board_parts, "in_dev", Prs2())
    assert svc.settle() == [("K-1", "merged")]


@pytest.mark.parametrize("edited", [False, True])
def test_what_the_preview_shows_is_byte_for_byte_what_is_sent(board_parts, edited):
    state, commands = board_parts
    forge = Forge()
    state.tickets["K-1"].stage = "ready_to_dispatch"
    workspace = Workspace()
    workspace.unpushed = lambda key: []
    publish = publisher(state, commands, forge, workspace)
    if edited:  # a browser sends CRLF; nothing is sent by saving
        publish.edit_draft("K-1", "My own title", "First line\r\nSecond line")
        assert forge.opened == []
    shown = publish.proposal("K-1")
    assert (shown["repo"], shown["branch"], shown["base"]) == ("o/r", "pp-K-1", "main")
    publish.open_pull_request("K-1", confirm=True)
    assert forge.opened == [("o/r", "pp-K-1", shown["title"])] and forge.bodies == [shown["body"]]
    if edited:
        assert shown["title"] == "My own title" and shown["body"].startswith("First line\nSecond line\n\n")


def test_only_a_ticket_waiting_to_be_dispatched_has_a_proposal(board_parts):
    state, commands = board_parts
    state.tickets["K-1"].stage = "in_dev"
    publish = publisher(state, commands, Forge())
    assert publish.proposal("K-1") is None
    with pytest.raises(PublishBlocked, match="not waiting to be dispatched"):
        publish.edit_draft("K-1", "t", "b")
