"""Following merged changes: only a merged ticket whose Dev record lists commits is followed, each window is checked once when
its day comes, and what could not be traced is kept apart from the rates."""

import json
import sqlite3
from types import SimpleNamespace

from pokepod.adapters.persistence.sqlite.outcomes import SCHEMA, SqliteOutcomes
from pokepod.application.delivery.outcomes import NOT_TRACED, OutcomeTracker
from pokepod.domain.delivery import worklog
from pokepod.domain.execution.outcomes import DAY, measure

MERGED = 1_000_000


def ev(kind, detail, at=1):
    return SimpleNamespace(kind=kind, detail=detail if isinstance(detail, str) else json.dumps(detail), at=at, to_value=None)


def record(commits, overall="followed"):
    return ev(worklog.WORK, {"steps": [], "overall": overall, "commits": commits})


class Reader:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def check(self, commits, merged_at, days):
        self.asked.append((tuple(commits), days))
        return self.answers.get(tuple(commits))


def tracker(histories, reader, now, models=None):
    conn = sqlite3.connect(":memory:")
    for statement in SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
    store = SqliteOutcomes(conn)
    return OutcomeTracker(store=store, keys=lambda: sorted(histories), history=lambda k: histories[k], reader=reader,
                          model_for=lambda k: (models or {}).get(k, ""), clock=lambda: float(now)), store


GOOD = measure(written=10, surviving=8, unattributable=0, rewritten=2, fixes=1)
GONE = None


def test_only_merged_tickets_with_commits_are_followed_and_each_window_runs_once():
    histories = {"A-1": [record(["a1"]), ev("pr_ended", "merged", MERGED)],
                 "A-2": [record(["b1"])],  # not merged
                 "A-3": [ev("pr_ended", "merged", MERGED)],  # no record
                 "A-4": [record(["d1"]), ev("pr_ended", "closed", MERGED)]}  # closed, not merged
    reader = Reader({("a1",): GOOD})
    t, store = tracker(histories, reader, MERGED + 8 * DAY, {"A-1": "claude-sonnet-5-5"})
    assert t.check() == 1 and reader.asked == [(("a1",), 7)]
    assert t.check() == 0  # the 7-day check is not repeated
    t2, _ = tracker(histories, reader, MERGED + 40 * DAY, {"A-1": "claude-sonnet-5-5"})
    assert [c["key"] for c in store.changes()] == ["A-1"]


def test_a_rework_adds_its_commits_and_the_newest_word_counts():
    histories = {"A-1": [record(["a1"], "followed"), record(["a1", "a2"], "better_way"), ev("pr_ended", "merged", MERGED)]}
    t, store = tracker(histories, Reader({}), MERGED + 8 * DAY)
    t.sync()
    assert store.changes()[0]["commits"] == ["a1", "a2"] and store.changes()[0]["overall"] == "better_way"


def test_what_could_not_be_traced_is_kept_and_not_counted_in_a_rate():
    histories = {"A-1": [record(["a1"], "followed"), ev("pr_ended", "merged", MERGED)],
                 "A-2": [record(["b1"], "better_way"), ev("pr_ended", "merged", MERGED)]}
    reader = Reader({("a1",): GOOD, ("b1",): GONE})
    t, store = tracker(histories, reader, MERGED + 8 * DAY, {"A-1": "m1", "A-2": "m2"})
    t.check()
    got = t.summary()
    assert got["followed"] == 2 and got["checked"] == 2 and got["untraced"] == 1
    assert [(r["overall"], r["survival"], r["fixes"]) for r in got["by_outcome"]] == [("followed", 0.8, 1)]
    assert [r["model"] for r in got["by_model"]] == ["m1"]
    assert [c["reason"] for c in store.checks() if c["key"] == "A-2"] == [NOT_TRACED]


def test_nothing_followed_yet_says_nothing():
    t, _ = tracker({"A-1": [record(["a1"])]}, Reader({}), MERGED)
    assert t.summary() is None


def test_an_older_record_without_commits_is_followed_by_what_git_says_names_the_ticket():
    class Finder(Reader):
        def commits_for(self, key, merged_at):
            self.looked = (key, merged_at)
            return ["abc1"] if key == "A-3" else []

    histories = {"A-3": [ev("pr_ended", "merged", MERGED)],  # merged, but no Dev record lists commits
                 "A-5": [ev("pr_ended", "merged", MERGED)]}  # and git finds nothing for this one
    reader = Finder({("abc1",): GOOD})
    t, store = tracker(histories, reader, MERGED + 8 * DAY)
    assert t.check() == 1 and [c["key"] for c in store.changes()] == ["A-3"]
    assert store.changes()[0]["commits"] == ["abc1"] and reader.asked == [(("abc1",), 7)]


def test_a_record_that_lists_commits_is_not_second_guessed_by_git():
    class Finder(Reader):
        def commits_for(self, key, merged_at):
            raise AssertionError("git must not be asked when the record has its commits")

    t, store = tracker({"A-1": [record(["a1"]), ev("pr_ended", "merged", MERGED)]}, Finder({("a1",): GOOD}), MERGED + 8 * DAY)
    assert t.check() == 1


def test_git_that_cannot_be_read_leaves_the_ticket_unfollowed_without_failing_the_check():
    class Broken(Reader):
        def commits_for(self, key, merged_at):
            raise OSError("no git")

    t, store = tracker({"A-3": [ev("pr_ended", "merged", MERGED)]}, Broken({}), MERGED + 8 * DAY)
    assert t.check() == 0 and store.changes() == []
