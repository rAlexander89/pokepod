"""Dev's report against the plan: its words, the comment it becomes, how it is counted, and what git later shows of its lines."""

import pytest

from pokepod.domain.delivery import worklog
from pokepod.domain.execution import evals, outcomes

PLAN = worklog.plan([{"category": "logic", "what": "match on title"}, {"category": "ui", "what": "add a banner"}])
DONE = {"step": 1, "outcome": "done", "what": "matched on title"}


def work(*steps, overall="followed", note="", previous=None):
    return worklog.work(list(steps), PLAN, note, overall, previous)


def test_the_overall_words_are_the_same_on_replays_and_tickets():
    assert evals.REPORTS == tuple(worklog.OVERALL)


def test_a_step_that_did_not_go_as_planned_says_why():
    with pytest.raises(ValueError, match="why"):
        work(DONE, {"step": 2, "outcome": "not_needed", "what": "skipped"}, overall="better_way")
    log = work(DONE, {"step": 2, "outcome": "not_needed", "what": "skipped", "why": "the page has one"}, overall="better_way")
    assert log["overall"] == "better_way" and log["steps"][1]["why"] == "the page has one"


def test_the_overall_word_fits_the_steps():
    banner = {"step": 2, "outcome": "disagreed", "what": "did not add it", "why": "the design says no banners"}
    with pytest.raises(ValueError, match="overall"):
        work(DONE, banner, overall="followed")
    with pytest.raises(ValueError, match="disagreed"):
        work(DONE, {"step": 2, "outcome": "done", "what": "x"}, overall="disagreed")
    with pytest.raises(ValueError, match="followed"):
        work(DONE, {"step": 2, "outcome": "done", "what": "x"}, {"step": 0, "outcome": "added", "category": "tests",
                                                                  "what": "t", "why": "y"})
    with pytest.raises(ValueError, match="overall"):
        work(DONE, {"step": 2, "outcome": "done", "what": "x"}, overall="")
    assert worklog.material(work(DONE, banner, overall="disagreed")) == [worklog.work(
        [DONE, banner], PLAN, "", "disagreed")["steps"][1]]
    anyway = {"step": 2, "outcome": "disagreed_done", "what": "added it", "why": "it was asked for"}
    assert worklog.material(work(DONE, anyway, overall="disagreed")) == []  # done anyway: nothing was skipped


def test_a_rework_says_what_changed_and_names_the_note_before():
    first = work(DONE, {"step": 2, "outcome": "done", "what": "x"})
    first["head"] = "abcdef1234"
    with pytest.raises(ValueError, match="rework"):
        work(DONE, {"step": 2, "outcome": "done", "what": "x"}, previous=first)
    again = work(DONE, {"step": 2, "outcome": "done", "what": "x"}, note="fixed the review's two points", previous=first)
    text = worklog.comment(again)
    assert "Rework. The last note said: Followed the plan (at abcdef12)." in text and "fixed the review's two points" in text


def test_the_comment_names_the_outcome_each_step_and_its_why():
    log = work(DONE, {"step": 2, "outcome": "changed", "what": "put it in the header", "why": "the footer is hidden"},
               {"step": 0, "outcome": "added", "category": "tests", "what": "a test", "why": "none existed"}, overall="better_way")
    lines = worklog.comment(log).splitlines()
    assert lines[0] == "Dev note: Found a better way."
    assert "- Step 2 (done differently): put it in the header. Why: the footer is hidden" in lines
    assert "- Not in the plan (added): a test. Why: none existed" in lines


def test_the_review_and_dev_are_compared_step_by_step():
    log = work(DONE, {"step": 2, "outcome": "not_needed", "what": "skipped", "why": "no need"}, overall="better_way")
    review = worklog.review("too_big", "x", [{"step": 1, "judgement": "not_needed"}, {"step": 2, "judgement": "not_needed"}], planned=PLAN)
    got = worklog.agreement({worklog.WORK: log, worklog.REVIEW: review})
    assert got == {"compared": 2, "agreed": 1, "dev_missed": 1, "dev_overcalled": 0}
    assert worklog.agreement({worklog.WORK: log}) is None
    numbers = worklog.summarize([{worklog.PLAN: PLAN, worklog.WORK: log, worklog.REVIEW: review}])
    assert numbers["overall"]["better_way"] == 1 and numbers["agreement"]["dev_missed"] == 1


DIFF = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -3,2 +3,0 @@ x
-old
-older
@@ -9 +7,2 @@ y
-one
+two
+three
diff --git a/new.py b/new.py
--- /dev/null
+++ b/new.py
@@ -0,0 +1,3 @@
+a
+b
+c
"""


def test_a_diff_is_read_for_lines_added_and_taken_away():
    assert outcomes.added(DIFF) == {"a.py": 2, "new.py": 3}
    assert outcomes.removed(DIFF) == {"a.py": [(3, 2), (9, 1)]}


def test_blame_is_read_as_one_commit_per_line():
    a, b = "a" * 40, "b" * 40
    text = f"{a} 1 1 1\nauthor x\n\tline\n{b} 5 2 1\nauthor y\n\tline two\n{a} 3 3\nauthor x\n\tthree\n"
    assert outcomes.blamed(text) == [a, b, a]


def test_the_rates_leave_out_what_could_not_be_traced_and_say_so():
    got = outcomes.measure(written=100, surviving=60, unattributable=20, rewritten=10, fixes=1)
    assert got["traced"] == 80 and got["survival"] == 0.75 and got["churn"] == 0.125 and got["unattributable"] == 20
    assert outcomes.measure(written=5, surviving=0, unattributable=5, rewritten=0, fixes=0)["survival"] is None


def test_a_window_is_due_once_its_day_has_come():
    day = outcomes.DAY
    assert outcomes.due(1000, 1000 + 8 * day, set()) == [7]
    assert outcomes.due(1000, 1000 + 31 * day, {7}) == [30]
    assert outcomes.due(1000, 1000 + 100 * day, {7, 30, 90}) == []
    assert outcomes.due(1000, 1000, set()) == []


def test_fix_commits_are_told_by_their_words():
    assert outcomes.is_fix("Revert \"add banner\"") and outcomes.is_fix("fix: the title match") and not outcomes.is_fix("feat: banner")
