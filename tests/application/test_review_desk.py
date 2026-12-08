"""The review desk: the harness reads an open pull request into notes, and the PR agent answers through it."""

import pytest

from tests.fakes import MemoryBoardQueries, MemoryBoardState, MemoryBoardUnitOfWork
from pokepod.application.board.tickets import TicketCommands
from pokepod.application.delivery.review import ReviewDesk
from pokepod.bootstrap import build_event_bus
from pokepod.domain.board.errors import BoardError
from pokepod.domain.delivery import review
from pokepod.domain.shared.automation import from_config

URL = "https://github.com/acme/app/pull/7"
INLINE = {"key": "inline:11", "kind": "inline", "id": 11, "author": "sam", "body": "rename this", "path": "a.py", "line": 4,
          "at": "2026-12-01T10:00:00Z"}
COMMENT = {"key": "comment:21", "kind": "comment", "id": 21, "author": "lee", "body": "what about mobile?",
           "at": "2026-12-01T09:00:00Z"}


class Forge:
    name = "github"

    def __init__(self):
        self.feedback = {"ok": True, "state": "OPEN", "decision": "CHANGES_REQUESTED", "approvals": 1,
                         "changes_requested": ["sam"], "items": [INLINE, COMMENT]}
        self.replies, self.reply_ok = [], True

    def pr_feedback(self, url):
        return self.feedback

    def reply_to_review(self, url, item_key, body):
        self.replies.append((url, item_key, body))
        return self.reply_ok


@pytest.fixture
def desk():
    state = MemoryBoardState()
    state.add_ticket("K-1", "dispatched", summary="add search")
    commands = TicketCommands(lambda: MemoryBoardUnitOfWork(state), lambda: 9.0, build_event_bus())
    commands.record_note("K-1", "harness", "pr", URL)
    forge = Forge()
    return ReviewDesk(commands=commands, queries=MemoryBoardQueries(state), forge_for_url=lambda url: forge,
                      auto_reply=lambda: True), commands, forge, state


@pytest.fixture
def asking(desk):
    """The same pull request, but replies wait for the person (the default)."""
    d, commands, forge, state = desk
    return ReviewDesk(commands=commands, queries=MemoryBoardQueries(state), forge_for_url=lambda url: forge), commands, forge, state


def events(state, kind, key="K-1"):
    return [e for e in state.history[key] if e.kind == kind]


# --- the harness reads the pull request --------------------------------------------------------------------------

def test_new_feedback_is_written_as_notes_and_wakes_the_agent_once(desk):
    d, commands, forge, state = desk
    assert d.observe() == ["K-1"]
    assert [i["key"] for i in review.pending(commands.last_note("K-1", review.ITEMS), None)] == ["inline:11", "comment:21"]
    assert review.state(commands.last_note("K-1", review.STATE))["decision"] == "CHANGES_REQUESTED"
    assert d.observe() == []  # nothing new since: no second wake-up, no second comment


def test_only_the_new_items_wake_the_agent_again(desk):
    d, commands, forge, state = desk
    d.observe()
    d.reply("K-1", "inline:11", "Done.")
    forge.feedback["items"] = [INLINE, COMMENT, {**COMMENT, "key": "comment:22", "id": 22, "body": "and tablet?"}]
    assert d.observe() == ["K-1"]
    assert [i["key"] for i in d.feedback("K-1")["items"]] == ["comment:21", "comment:22"]  # the answered one is not back


def test_a_pull_request_that_cannot_be_read_changes_nothing(desk):
    d, commands, forge, state = desk
    forge.feedback = {"ok": False, "error": "HTTP 502"}
    assert d.observe() == [] and commands.last_note("K-1", review.ITEMS) is None


def test_a_pull_request_that_ended_is_left_to_settle_and_nothing_is_answered(desk):
    d, commands, forge, state = desk
    forge.feedback = {**forge.feedback, "state": "CLOSED"}
    assert d.observe() == [] and commands.last_note("K-1", review.ITEMS) is None and commands.get("K-1").flags == []
    forge.feedback = {**forge.feedback, "state": "OPEN"}
    commands.record_note("K-1", "harness", review.ENDED, "closed")     # settle already dealt with it
    assert d.observe() == [] and commands.last_note("K-1", review.ITEMS) is None


def test_only_dispatched_tickets_with_a_pull_request_are_read(desk):
    d, commands, forge, state = desk
    state.add_ticket("K-2", "dispatched")      # no pull request recorded
    state.add_ticket("K-3", "in_dev")
    commands.record_note("K-3", "harness", "pr", URL)
    assert d.observe() == ["K-1"]


# --- what the agent can do ---------------------------------------------------------------------------------------

def test_a_reply_goes_to_the_forge_with_the_authors_name_and_marks_the_item_answered(desk):
    d, commands, forge, state = desk
    assert d.observe() == ["K-1"] and "2 new review comment(s)" in events(state, "comment")[0].detail
    d.reply("K-1", "comment:21", "Mobile is covered by the existing breakpoint test.")
    url, item, body = forge.replies[0]
    assert (url, item) == (URL, "comment:21")
    assert body.startswith("@lee Mobile is covered") and "Generated with [Claude Code]" in body
    assert [i["key"] for i in d.feedback("K-1")["items"]] == ["inline:11"]
    d.reply("K-1", "inline:11", "Renamed.")
    assert forge.replies[1][2].startswith("Renamed.")  # an inline reply is in the thread, so it names no one
    assert d.feedback("K-1")["items"] == []


def test_a_reply_needs_text_and_an_item_that_is_waiting(desk):
    d, commands, forge, state = desk
    d.observe()
    with pytest.raises(BoardError, match="needs text"):
        d.reply("K-1", "inline:11", "   ")
    with pytest.raises(BoardError, match="not waiting for an answer"):
        d.reply("K-1", "inline:999", "hi")
    with pytest.raises(BoardError, match="characters"):
        d.reply("K-1", "inline:11", "x" * (review.MAX_REPLY + 1))
    assert forge.replies == []


def test_a_reply_that_cannot_be_posted_is_an_error_and_the_item_stays_waiting(desk):
    d, commands, forge, state = desk
    d.observe()
    forge.reply_ok = False
    with pytest.raises(BoardError, match="could not be posted"):
        d.reply("K-1", "inline:11", "Done.")
    assert len(d.feedback("K-1")["items"]) == 2


def test_rework_writes_the_feedback_on_the_ticket_and_sends_it_back_to_refinement(desk):
    d, commands, forge, state = desk
    d.observe()
    out = d.request_rework("K-1", "rename the helper and cover mobile", ["inline:11", "comment:21"])
    assert out["moved_to"] == "in_refinement" and commands.get("K-1").stage == "in_refinement"
    assert d.feedback("K-1")["items"] == []
    text = [e.detail for e in events(state, "comment") if e.actor == "pr_agent"][-1]
    assert "sam on a.py:4: rename this" in text and "lee: what about mobile?" in text
    assert "rename the helper and cover mobile" in text and URL in text


def test_rework_names_its_items_and_its_plan_and_only_pending_items(desk):
    d, commands, forge, state = desk
    d.observe()
    with pytest.raises(BoardError, match="name the items"):
        d.request_rework("K-1", "do it", [])
    with pytest.raises(BoardError, match="name the items"):
        d.request_rework("K-1", "  ", ["inline:11"])
    with pytest.raises(BoardError, match="not waiting"):
        d.request_rework("K-1", "do it", ["inline:404"])
    assert commands.get("K-1").stage == "dispatched"


def test_a_draft_is_kept_for_the_commit_it_was_written_for_and_only_before_dispatch(desk):
    d, commands, forge, state = desk
    with pytest.raises(BoardError, match="not waiting to be dispatched"):
        d.draft("K-1", "abc", "K-1: add search", "body")
    state.tickets["K-1"].stage = "ready_to_dispatch"
    with pytest.raises(BoardError, match="title and a description"):
        d.draft("K-1", "abc", "", "body")
    d.draft("K-1", "abc", "K-1: add search", "Adds search.")
    assert review.draft_for(commands.last_note("K-1", review.DRAFT), "abc") == ("K-1: add search", "Adds search.")
    assert review.draft_for(commands.last_note("K-1", review.DRAFT), "new") is None


def test_a_ticket_with_no_pull_request_has_nothing_to_answer(desk):
    d, commands, forge, state = desk
    state.add_ticket("K-9", "dispatched")
    with pytest.raises(BoardError, match="no pull request"):
        d.feedback("K-9")


# --- one wake-up of the loop ---------------------------------------------------------------------------------------

def test_a_cycle_reads_the_reviews_and_pushes_the_next_round_to_the_open_pull_request(desk):
    from pokepod.application.delivery.publish import PublishBlocked
    from pokepod.application.harness.cycle import HarnessCycle
    d, commands, forge, state = desk
    forge.feedback["ok"] = True
    pushed, logged = [], []

    class Publish:
        def settle(self): return []
        def refreshable(self): return ["K-3"]
        def awaiting_update(self): return ["K-1", "K-2"]

        def keep_current(self, key, *, confirm):
            assert confirm is True
            pushed.append(f"refresh {key}")

        def open_pull_request(self, key, *, confirm):
            assert confirm is True
            if key == "K-2":
                raise PublishBlocked("could not push pp-K-2: denied")
            pushed.append(key)

    cycle = object.__new__(HarnessCycle)
    cycle._publish, cycle._reviews = Publish(), d
    cycle._settings = type("S", (), {"pr_replies": "auto", "automation": from_config(True, {})})()
    cycle._log = type("Log", (), {"log": staticmethod(logged.append)})()
    cycle.observe()
    assert pushed == ["refresh K-3", "K-1"]
    assert "K-3: brought its open pull request up to date with main" in logged
    assert "K-1: new review comments on its pull request" in logged
    assert "K-1: pushed the changes to its open pull request" in logged
    assert "K-2: not pushed: could not push pp-K-2: denied" in logged


def test_a_pull_request_that_cannot_be_read_is_logged_not_silent(desk):
    from pokepod.application.harness.cycle import HarnessCycle
    d, commands, forge, state = desk
    forge.feedback = {"ok": False, "error": "HTTP 502"}
    logged = []

    class Publish:
        def settle(self): return []
        def refreshable(self): return []
        def awaiting_update(self): return []

    cycle = object.__new__(HarnessCycle)
    cycle._publish, cycle._reviews = Publish(), d
    cycle._settings = type("S", (), {"pr_replies": "auto", "automation": from_config(True, {})})()
    cycle._log = type("Log", (), {"log": staticmethod(logged.append)})()
    cycle.observe()
    assert logged == ["could not read review feedback: K-1: HTTP 502"]


# --- replies wait for the person (the default) -------------------------------------------------------------------

def test_by_default_a_reply_is_drafted_and_nothing_is_posted(asking):
    d, commands, forge, state = asking
    d.observe()
    out = d.reply("K-1", "comment:21", "Mobile is covered by the breakpoint test.")
    assert out["drafted"] == "comment:21" and forge.replies == []
    [draft] = d.drafts("K-1")
    assert draft["item"] == "comment:21" and draft["to"] == "lee" and draft["body"].startswith("@lee Mobile is covered")
    assert draft["about"] == "lee: what about mobile?"
    assert [i["key"] for i in d.feedback("K-1")["items"]] == ["inline:11"]  # answered as far as the agent goes: it is not asked again


def test_the_person_posts_a_draft_as_written_or_edited_and_it_leaves_the_queue(asking):
    d, commands, forge, state = asking
    d.observe()
    d.reply("K-1", "comment:21", "Covered.")
    d.reply("K-1", "inline:11", "Renamed.")
    d.post_reply("K-1", "comment:21")
    d.post_reply("K-1", "inline:11", body="Renamed it to fetch_titles.")
    assert [(i, b.split("\n")[0]) for _, i, b in forge.replies] == [("comment:21", "@lee Covered."),
                                                                  ("inline:11", "Renamed it to fetch_titles.")]
    assert d.drafts("K-1") == []
    posted = [e.detail for e in events(state, "comment") if e.actor == "user"]
    assert len(posted) == 2 and "Posted a reply" in posted[0]


def test_a_draft_that_cannot_be_posted_stays_a_draft(asking):
    d, commands, forge, state = asking
    d.observe()
    d.reply("K-1", "inline:11", "Renamed.")
    forge.reply_ok = False
    with pytest.raises(BoardError, match="could not be posted"):
        d.post_reply("K-1", "inline:11")
    assert [x["item"] for x in d.drafts("K-1")] == ["inline:11"]
    with pytest.raises(BoardError, match="no drafted reply"):
        d.post_reply("K-1", "inline:404")


def test_a_discarded_draft_is_gone_and_nothing_is_posted(asking):
    d, commands, forge, state = asking
    d.observe()
    d.reply("K-1", "inline:11", "Renamed.")
    d.discard_reply("K-1", "inline:11")
    assert d.drafts("K-1") == [] and forge.replies == []


def test_a_reply_to_a_failing_check_is_refused_and_it_is_acted_on_instead(desk):
    d, commands, forge, state = desk
    forge.feedback["items"] = [{"key": "check:build:abc12345", "kind": "check", "id": "build", "author": "CI", "at": "~",
                                "body": "The check 'build' failed on abc12345. Details: https://ci/1"}]
    d.observe()
    with pytest.raises(BoardError, match="cannot be answered"):
        d.reply("K-1", "check:build:abc12345", "ok")
    d.request_rework("K-1", "fix the build", ["check:build:abc12345"])
    assert commands.get("K-1").stage == "in_refinement"


# --- the repo's merge requirements ------------------------------------------------------------------------------

def test_the_ticket_says_once_when_the_pull_request_meets_the_repos_merge_requirements(desk):
    d, commands, forge, state = desk
    forge.feedback = {**forge.feedback, "items": [], "ready": False, "blockers": ["it needs 1 more approval"]}
    d.observe()
    assert commands.last_note("K-1", review.READY) is None or commands.last_note("K-1", review.READY) == "no"
    forge.feedback = {**forge.feedback, "ready": True, "blockers": []}
    d.observe()
    d.observe()
    ready = [e for e in events(state, "comment") if "meets the repo's merge requirements" in e.detail]
    assert len(ready) == 1 and commands.last_note("K-1", review.READY) == "yes"
    forge.feedback = {**forge.feedback, "ready": False, "blockers": ["the check build failed"]}
    d.observe()
    assert commands.last_note("K-1", review.READY) == "no"
    assert "ready" in review.state(commands.last_note("K-1", review.STATE))


def test_a_pull_request_that_does_not_point_at_main_is_not_followed(desk):
    d, commands, forge, state = desk
    forge.feedback = {**forge.feedback, "base": "pp-K-0"}
    assert d.observe() == [] and commands.last_note("K-1", review.ITEMS) is None
    forge.feedback = {**forge.feedback, "base": "main"}
    assert d.observe() == ["K-1"]


def test_when_replies_wait_for_the_person_the_cycle_pushes_nothing_by_itself(desk):
    from pokepod.application.harness.cycle import HarnessCycle
    d, commands, forge, state = desk

    class Publish:
        def settle(self): return []
        def refreshable(self): raise AssertionError("must not look for branches to push")
        def awaiting_update(self): raise AssertionError("must not push")

    cycle = object.__new__(HarnessCycle)
    cycle._publish, cycle._reviews = Publish(), d
    cycle._settings = type("S", (), {"pr_replies": "ask", "automation": from_config(True, {})})()
    cycle._log = type("Log", (), {"log": staticmethod(lambda m: None)})()
    cycle.observe()   # it still reads the reviews, so the person sees what is waiting
    assert commands.last_note("K-1", review.ITEMS)
