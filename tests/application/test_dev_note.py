"""Dev's record is also one comment on the internal pull request, a flag when Dev refused a step, and a rework refers back."""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from pokepod.domain.delivery import worklog
from pokepod.entrypoints.web.app import create_app
from tests.application.test_intake import do, run, tools, world

PLAN = [{"category": "logic", "what": "match on title"}, {"category": "ui", "what": "add a banner"}]
DONE = {"step": 1, "outcome": "done", "what": "matched on title"}
SKIPPED = {"step": 2, "outcome": "disagreed", "what": "did not add the banner", "why": "the design forbids banners"}
SENTINEL = "SENTINEL-sk-9f8e7d6c5b4a39281706f5e4d3c2b1a0"


class Branch:
    """A toolbox that knows only what record_work asks of it."""
    def __init__(self, head="a1b2c3d4e5f6", ids=("a1b2c3d4e5f6",)):
        self._head, self._ids = head, list(ids)

    def head(self):
        return self._head

    def branch_ids(self):
        return self._ids


def dev(container, call, toolbox=None):
    from pokepod.application.execution.gateway import RunTools
    with container.session() as s:
        return call(RunTools(role="dev", key="ABC-1", commands=s.tickets, queries=s.queries, toolbox=toolbox, app=None))


def in_dev(tmp_path):
    container, agents = world(tmp_path)
    with container.session() as s:
        for to in ("ready_for_dev", "in_dev"):
            s.tickets.move_stage("ABC-1", to, "user", "go")
    tools(container, "staff", "ABC-1", lambda t: t.record_plan(PLAN))
    return container, agents


def comments(container):
    return do(container, lambda s: s.queries.ticket_detail("ABC-1")["comments"])


def test_a_record_leaves_exactly_one_comment_that_names_the_outcome(tmp_path):
    container, _ = in_dev(tmp_path)
    got = dev(container, lambda t: t.record_work([DONE, {"step": 2, "outcome": "changed", "what": "put it in the header",
                                                          "why": "the footer is hidden"}], "kept it small", "better_way"), Branch())
    assert got["commented"] and not got["flagged"]
    found = [c for c in comments(container) if c["body"].startswith("Dev note:")]
    assert len(found) == 1 and found[0]["author"] == "dev"
    assert "Found a better way" in found[0]["body"] and "Why: the footer is hidden" in found[0]["body"]
    with pytest.raises(ValueError, match="already recorded"):
        dev(container, lambda t: t.record_work([DONE, SKIPPED], "", "disagreed"), Branch())
    assert len([c for c in comments(container) if c["body"].startswith("Dev note:")]) == 1


def test_a_rework_adds_a_new_note_that_refers_to_the_last_and_needs_its_own_words(tmp_path):
    container, _ = in_dev(tmp_path)
    dev(container, lambda t: t.record_work([DONE, {"step": 2, "outcome": "done", "what": "banner"}], "", "followed"), Branch())
    with container.session() as s:
        for to in ("pr_open", "in_dev"):
            s.tickets.move_stage("ABC-1", to, "user", "review sent it back")
    with pytest.raises(ValueError, match="rework"):
        dev(container, lambda t: t.record_work([DONE, {"step": 2, "outcome": "done", "what": "banner"}], "", "followed"), Branch("f00d"))
    dev(container, lambda t: t.record_work([DONE, {"step": 2, "outcome": "done", "what": "banner"}], "renamed what the review asked",
                                           "followed"), Branch("f00dfeed1234", ["a1b2c3d4e5f6", "f00dfeed1234"]))
    notes = [c["body"] for c in comments(container) if c["body"].startswith("Dev note:")]
    assert len(notes) == 2 and "Rework. The last note said: Followed the plan (at a1b2c3d4)." in notes[1]
    assert "renamed what the review asked" in notes[1] and "Rework" not in notes[0]


def test_a_step_dev_refused_is_a_flag_for_the_person_and_shows_to_the_reviewer(tmp_path):
    container, _ = in_dev(tmp_path)
    got = dev(container, lambda t: t.record_work([DONE, SKIPPED], "", "disagreed"), Branch())
    assert got["flagged"]
    flags = do(container, lambda s: s.tickets.open_questions("ABC-1"))
    assert flags and "did not do plan step 2" in json.dumps(flags).lower()
    body = [c["body"] for c in comments(container) if c["body"].startswith("Dev note:")][0]
    assert "disagreed, not done" in body and "the design forbids banners" in body
    # what the work reviewer and the QA planner are told includes Dev's word and its disagreement
    history = do(container, lambda s: s.tickets.history("ABC-1"))
    told = worklog.brief("qa_planner", history)
    assert "disagreed" in told and "did not add the banner" in told


def test_done_anyway_is_noted_but_does_not_stop_the_ticket(tmp_path):
    container, _ = in_dev(tmp_path)
    got = dev(container, lambda t: t.record_work([DONE, {"step": 2, "outcome": "disagreed_done", "what": "added the banner",
                                                          "why": "it was asked for"}], "", "disagreed"), Branch())
    assert not got["flagged"] and not do(container, lambda s: s.tickets.open_questions("ABC-1"))


def test_a_secret_in_the_words_never_reaches_the_comment_the_record_or_the_page(tmp_path):
    container, _ = in_dev(tmp_path)
    dev(container, lambda t: t.record_work(
        [DONE, {"step": 2, "outcome": "changed", "what": f"read API_TOKEN={SENTINEL} from .env.local", "why": f"key {SENTINEL}",
                "files": [f"{SENTINEL}.txt"]}], f"used {SENTINEL}", "better_way"), Branch())
    assert SENTINEL not in json.dumps([c["body"] for c in comments(container)])
    assert SENTINEL not in json.dumps([e.detail for e in do(container, lambda s: s.tickets.history("ABC-1"))])
    client = TestClient(create_app(config_path=container.config_path, db_path=container.db_path, webhook_token="t",
                                   plugins=container.plugins))
    assert SENTINEL not in client.get("/sprints/ticket/ABC-1").text


def test_the_commits_are_kept_so_the_lines_can_be_followed_later(tmp_path):
    container, _ = in_dev(tmp_path)
    dev(container, lambda t: t.record_work([DONE, {"step": 2, "outcome": "done", "what": "banner"}], "", "followed"),
        Branch(ids=["a" * 40, "b" * 40]))
    kept = worklog.latest(do(container, lambda s: s.tickets.history("ABC-1")))[worklog.WORK]
    assert kept["commits"] == ["a" * 40, "b" * 40] and kept["head"] == "a1b2c3d4e5f6"
    # a toolbox that cannot list its branch does not stop the record
    other, _ = in_dev(tmp_path / "other")
    dev(other, lambda t: t.record_work([DONE, {"step": 2, "outcome": "done", "what": "banner"}], "", "followed"),
        SimpleNamespace(head=lambda: "abc"))
    assert worklog.latest(do(other, lambda s: s.tickets.history("ABC-1")))[worklog.WORK]["commits"] == []


def test_the_ticket_page_shows_the_dev_note_beside_the_plan(tmp_path):
    container, _ = in_dev(tmp_path)
    dev(container, lambda t: t.record_work([DONE, SKIPPED], "the banner breaks the header", "disagreed"), Branch())
    client = TestClient(create_app(config_path=container.config_path, db_path=container.db_path, webhook_token="t",
                                   plugins=container.plugins))
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Dev&#39;s note on the pull request" in page or "Dev's note on the pull request" in page
    assert "Disagreed with the plan" in page and "the banner breaks the header" in page and "the design forbids banners" in page
    assert "dev_no_record" not in page


def test_a_dev_that_ends_twice_without_recording_is_told_then_flagged(tmp_path):
    container, agents = in_dev(tmp_path)
    run(container, "dev")
    history = do(container, lambda s: s.tickets.history("ABC-1"))
    assert any(e.kind == worklog.NO_RECORD for e in history) and not do(container, lambda s: s.tickets.open_questions("ABC-1"))
    assert "ended without record_work" in worklog.brief("dev", history)
    run(container, "dev")
    flags = do(container, lambda s: s.tickets.open_questions("ABC-1"))
    assert flags and "without recording" in json.dumps(flags)
    # a Dev that did record is not noted
    other, _ = in_dev(tmp_path / "ok")
    dev(other, lambda t: t.record_work([DONE, {"step": 2, "outcome": "done", "what": "banner"}], "", "followed"), Branch())
    run(other, "dev")
    assert not any(e.kind == worklog.NO_RECORD for e in do(other, lambda s: s.tickets.history("ABC-1")))
