"""Paired runs, the pure rules: the cap on live agents, the measure both arms share, the totals and the blind labels."""

import json

import pytest

from pokepod.domain.execution import paired


def test_the_cap_is_one_agent_per_arm_and_two_in_all():
    assert paired.MAX_CONCURRENT_PER_ARM == 1 and paired.MAX_CONCURRENT_TOTAL == 2
    assert paired.admit({"harness": 0, "naked": 0}, "harness") is None
    assert paired.admit({"harness": 0, "naked": 1}, "harness") is None  # side by side: that is the two
    assert "already has an agent" in paired.admit({"harness": 1, "naked": 0}, "harness")
    assert "its roles take turns" in paired.admit({"harness": 1, "naked": 1}, "naked")
    assert "2 agents are running" in paired.admit({"harness": 0, "naked": 0, "other": 2}, "harness")
    with pytest.raises(paired.PairedError):
        paired.admit({}, "third")


def test_order_and_labels_follow_their_draws_and_are_independent():
    assert paired.order(0.1) == ["harness", "naked"] and paired.order(0.9) == ["naked", "harness"]
    assert paired.labels(0.1) == {"A": "harness", "B": "naked"} and paired.labels(0.9) == {"A": "naked", "B": "harness"}


def test_a_choice_names_the_arm_it_stands_for():
    mapping = {"A": "naked", "B": "harness"}
    assert paired.verdict_arm("a", mapping) == "naked" and paired.verdict_arm("B", mapping) == "harness"
    assert paired.verdict_arm("equal", mapping) == "equal"
    for bad in ("", "C", "harness", None):
        with pytest.raises(paired.PairedError):
            paired.verdict_arm(bad, mapping)


def test_stream_stats_reads_the_result_event_and_counts_tool_calls():
    lines = [json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use"}, {"type": "text"}, {"type": "tool_use"}]}}),
             "not json", json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use"}]}}),
             json.dumps({"type": "result", "num_turns": 9, "total_cost_usd": 0.4321})]
    assert paired.stream_stats("\n".join(lines)) == {"turns": 9, "tool_calls": 3, "cost_usd": 0.4321}
    assert paired.stream_stats("\n".join(lines[:3])) == {"turns": 2, "tool_calls": 3, "cost_usd": None}
    assert paired.stream_stats("") == {"turns": 0, "tool_calls": 0, "cost_usd": None}


def test_numstat_and_the_area_a_task_names():
    assert paired.numstat("3\t1\tsrc/a.py\n-\t-\timg/x.png\n\nbad") == [
        {"path": "src/a.py", "added": 3, "removed": 1}, {"path": "img/x.png", "added": 0, "removed": 0}]
    assert paired.area("Fix the crash in apps/link/src/login.astro, see README.md") == ["", "apps/link/src"]
    assert paired.area("Make the login nicer") == []
    assert paired.outside_area(["a.py"], []) is None  # a task that names no area has nothing outside it
    out = paired.outside_area(["apps/link/src/login.astro", "apps/link/src/x.ts", "apps/web/y.ts", "tests/test_x.py", "pkg/test_z.py"],
                              ["apps/link/src"])
    assert out == ["apps/web/y.ts"]  # tests never count


def test_tests_the_diff_adds_are_counted_in_test_files_only():
    patch = ("diff --git a/tests/test_a.py b/tests/test_a.py\nnew file mode 100644\n+def test_one():\n+    pass\n+def test_two():\n"
             "diff --git a/src/a.py b/src/a.py\n+def test_not_a_test_file():\n"
             "diff --git a/web/b.spec.ts b/web/b.spec.ts\n+it('works', () => {})\n"
             "diff --git a/tests/helper_tests.py b/tests/helper_tests.py\nnew file mode 100644\n+x = 1\n")
    assert paired.added_tests(patch) == 4  # two defs, one it(), and a new test file with none this can recognise
    assert paired.added_tests("") == 0


def test_the_judge_word_is_the_last_verdict_line():
    assert paired.parse_judge("x\nVerdict: fail - wrong\nmore\nVerdict: PASS: all there") == {"verdict": "pass", "reason": "all there"}
    assert paired.parse_judge("no verdict here") is None and paired.parse_judge(None) is None


def facts(**kw):
    base = {"tokens": {"new_input": 100, "output": 50, "cache_write": 10, "cache_read": 9000}, "seconds": 61.234,
            "stream": {"turns": 7, "tool_calls": 12, "cost_usd": 0.2}, "roles": 2,
            "files": [{"path": "src/a.py", "added": 10, "removed": 2}, {"path": "tests/test_a.py", "added": 8, "removed": 0}],
            "patch": "diff --git a/tests/test_a.py b/tests/test_a.py\n+def test_a():\n", "folders": ["src"], "tests_passed": True,
            "render": {"ok": True}, "judge": {"verdict": "pass", "reason": "done"}, "timed_out": False, "exit_code": 0,
            "final": "All done.\nOutcome: better_way - simpler"}
    base.update(kw)
    return base


def test_the_same_facts_give_the_same_numbers_whichever_arm_they_came_from():
    m = paired.measure(facts())
    assert m == paired.measure(facts())
    assert m["tokens_total"] == 160 and m["seconds"] == 61.2 and m["turns"] == 7 and m["tool_calls"] == 12 and m["agent_runs"] == 2
    assert (m["files_changed"], m["lines_added"], m["lines_removed"], m["new_tests"]) == (2, 18, 2, 1)
    assert m["outside_area"] == 0 and m["tests_passed"] is True and m["render_ok"] is True and m["judge"] == "pass"
    assert m["report"] == "better_way" and m["gave_up"] is False and m["timed_out"] is False


def test_a_run_with_no_change_or_a_timeout_counts_as_giving_up():
    assert paired.measure(facts(files=[], patch=""))["gave_up"] is True
    assert paired.measure(facts(timed_out=True, exit_code=None))["gave_up"] is True
    assert paired.measure(facts(exit_code=1))["failed"] is True
    assert paired.measure(facts(tests_passed=None, render=None, judge=None))["judge"] is None


def pair(i, verdict, nature="bug_fix", app="link", h=(100, 10), n=(200, 20)):
    def arm(tokens, secs, passed):
        return {"status": "done", "metrics": paired.measure(facts(tokens={"output": tokens}, seconds=secs, tests_passed=passed))}
    return {"id": i, "status": "done", "verdict": verdict, "nature": nature, "app": app,
            "arms": {"harness": arm(*h, True), "naked": arm(*n, False)}}


def test_the_totals_count_wins_and_take_the_median_cost_ratio():
    pairs = [pair(1, "harness"), pair(2, "naked", h=(300, 30), n=(100, 10)), pair(3, "equal"), pair(4, ""), pair(5, "harness", nature="feature", app="")]
    s = paired.summary(pairs)
    assert (s["pairs"], s["harness"], s["naked"], s["equal"], s["undecided"]) == (5, 2, 1, 1, 1)
    assert s["cost_ratio"] == 0.5 and s["time_ratio"] == 0.5  # ratios 0.5, 3.0, 0.5, 0.5, 0.5: the median
    assert s["harness_checks"]["tests_passed"] == 5 and s["naked_checks"]["tests_passed"] == 0
    assert set(s["by_nature"]) == {"bug_fix", "feature"} and "(none)" in s["by_app"] and s["enough"] is True
    assert paired.summary([pair(1, "")])["enough"] is False and paired.summary([])["pairs"] == 0


def test_a_run_may_start_only_when_paired_runs_are_on_and_this_weeks_cap_is_not_used():
    assert "off" in paired.may_start(False, 3, 0)
    assert "weekly cap is 3" in paired.may_start(True, 3, 3)
    assert paired.may_start(True, 3, 2) is None and paired.may_start(True, 0, 0) is None  # a cap below 1 is 1
    assert paired.week_start(10 * 86400) == 3 * 86400
