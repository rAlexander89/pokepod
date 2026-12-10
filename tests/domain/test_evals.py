import pytest

from pokepod.domain.execution import evals

TOK = {"new_input": 10, "output": 5, "cache_write": 1, "cache_read": 900}


def run(variant="base", case_id=1, passed=True, model="claude-sonnet-5-5", roles=(), tokens=TOK, **kw):
    return evals.result(case_id=case_id, variant=variant, model=model, changed_roles=list(roles), passed=passed,
                        tokens=tokens, seconds=12.0, **kw)


def test_a_case_needs_text_a_start_and_a_way_to_check():
    ok = evals.case("Fix login", "The login page 500s", "abc123", "tests", "pytest tests/x.py", "bug_fix")
    assert ok["nature"] == "bug_fix" and ok["check"] == "tests"
    with pytest.raises(evals.EvalError):
        evals.case("", "text", "abc", "judge")
    with pytest.raises(evals.EvalError):
        evals.case("t", "text", "", "judge")
    with pytest.raises(evals.EvalError):
        evals.case("t", "text", "abc", "tests")  # tests named but no command
    assert evals.case("t", "text", "abc", "judge", nature="made up")["nature"] == "other"


def test_a_result_is_checked():
    with pytest.raises(evals.EvalError):
        run(roles=["wizard"])
    with pytest.raises(evals.EvalError):
        run(tokens={**TOK, "output": -1})
    with pytest.raises(evals.EvalError):
        run(plan_steps=2, steps_not_needed=3)
    with pytest.raises(evals.EvalError):
        run(variant=" ")


def test_cache_reads_are_kept_out_of_what_a_run_cost():
    assert evals.spent(TOK) == 16


def test_compare_ranks_by_pass_rate_then_cost_and_says_when_there_are_too_few_runs():
    rows = evals.compare([run("base", i, True) for i in range(3)] + [run("base", 9, False)]
                         + [run("lean", i, True, tokens={**TOK, "output": 1}) for i in range(3)])
    assert [r["variant"] for r in rows] == ["lean", "base"]
    assert rows[0]["pass_rate"] == 1.0 and rows[1]["pass_rate"] == 0.75
    assert rows[0]["mean_tokens"] < rows[1]["mean_tokens"]
    assert all(r["enough"] for r in rows)
    assert not evals.compare([run("one", 1, True)])[0]["enough"]


def test_an_unchecked_run_counts_for_tokens_but_not_the_pass_rate():
    row = evals.compare([run("v", 1, None), run("v", 2, True)])[0]
    assert row["runs"] == 2 and row["checked"] == 1 and row["pass_rate"] == 1.0


def test_only_cases_both_variants_ran_are_comparable():
    found = [run("a", 1), run("a", 2), run("b", 2), run("b", 3)]
    assert evals.same_cases(found, "a", "b") == [2]


def test_sharing_sends_numbers_and_listed_words_only():
    mine = [run("my secret prompt idea", 7, True, model="my-private-model", roles=["dev"], plan_steps=3,
                steps_not_needed=1)]
    out = evals.public(mine, {7: "bug_fix"})
    assert out == {"schema": 3, "runs": [{"nature": "bug_fix", "model": "other", "changed_roles": ["dev"], "passed": True,
                                          "tokens": TOK, "plan_steps": 3, "steps_not_needed": 1}]}
    text = str(out)
    assert "secret" not in text and "private" not in text and "variant" not in text
    with pytest.raises(evals.EvalError):
        evals.public([], {})
