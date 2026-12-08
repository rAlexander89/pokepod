"""Pull requests a person opened settle their tickets too, with no agent and while paused (issue 68)."""
import pytest

from pokepod.bootstrap import Overrides
from pokepod.domain.delivery.hand_opened import verdict
from pokepod.entrypoints.web import auto_loop
from tests.builders import make_container, make_repo, payload, set_stage, sync, ticket


def pr(key, state="MERGED", merged=True, base="main", branch=None, title="work"):
    return {"url": f"https://g/p/{key}", "state": state, "merged": merged, "base": base,
            "branch": branch if branch is not None else f"feature/{key.lower()}-thing", "title": title}


def test_which_pull_requests_are_a_ticket_s_and_what_became_of_them():
    assert verdict("ABC-1", [pr("ABC-1")], "main")[0] == "merged"
    assert verdict("ABC-1", [pr("ABC-12")], "main") == ("", "")                       # another ticket
    assert verdict("ABC-1", [pr("X", branch="x", title="ABC-1: fix")], "main")[0] == "merged"
    assert verdict("ABC-1", [pr("ABC-1", base="pp-ABC-0")], "main") == ("", "")       # stacked: not shipped
    assert verdict("ABC-1", [pr("ABC-1", "CLOSED", False)], "main")[0] == "closed"
    assert verdict("ABC-1", [pr("ABC-1"), pr("ABC-1", "OPEN", False)], "main") == ("", "")


class Forge:
    def __init__(self, prs):
        self.prs, self.fail = prs, False

    def recent_prs(self, repo):
        if self.fail:
            raise RuntimeError("API rate limit exceeded")
        return self.prs

    def pr_status(self, url):
        return {"ok": False}


def world(tmp_path, prs, stages):
    forge = Forge(prs)
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"), overrides=Overrides(forge=forge))
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket(k) for k in stages]))
        for key, stage in stages.items():
            set_stage(s.conn, key, stage)
        s.pause.pause("user", 0)  # nothing here may depend on work running
    return container, forge


def state(container, key):
    with container.session() as s:
        t = s.tickets.get(key)
        return str(t.stage), sorted(t.flags)


def test_merged_is_done_closed_and_surprises_are_flagged(tmp_path):
    container, _ = world(tmp_path, [pr("ABC-1"), pr("ABC-2", "CLOSED", False), pr("ABC-3")],
                         {"ABC-1": "pr_in_review", "ABC-2": "pr_open", "ABC-3": "in_dev"})
    assert sorted(container.check_merges()) == [("ABC-1", "merged"), ("ABC-2", "closed"), ("ABC-3", "surprise")]
    assert state(container, "ABC-1") == ("done", [])
    assert state(container, "ABC-2") == ("pr_open", ["needs-human"])
    assert state(container, "ABC-3") == ("in_dev", ["needs-human"])
    assert container.check_merges() == []  # said once


def test_the_check_has_its_own_timer_and_waits_longer_after_a_failure(tmp_path):
    container, forge = world(tmp_path, [pr("ABC-1")], {"ABC-1": "pr_in_review"})
    forge.fail, waits, said = True, [], []
    auto_loop.watch_merges(container, auto_loop.Signals(), wait=waits.append, rounds=2, log=said.append)
    assert waits == [10, 240, 480] and "rate limit" in said[0]
    assert "rate limit" in container.freshness()["github_error"]
    forge.fail = False
    auto_loop.watch_merges(container, auto_loop.Signals(), wait=waits.append, rounds=1, log=said.append)
    assert waits[-1] == 120 and state(container, "ABC-1") == ("done", [])
    assert container.freshness()["github"] == "just now" and container.freshness()["github_error"] == ""


def test_old_jira_data_says_so(tmp_path):
    container, _ = world(tmp_path, [], {"ABC-1": "pr_in_review"})
    synced = container.freshness()
    assert synced["jira"]
    with container.session() as s:
        s.conn.execute("update sync_run set started_at = started_at - 90000, finished_at = finished_at - 90000")
        s.conn.commit()
    assert container.freshness()["jira_stale"] is True
