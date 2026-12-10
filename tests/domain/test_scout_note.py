"""Issue 107: the scout's note: merged without duplicates, cleaned of values, stale when the repo's instructions change."""
import json

from pokepod.domain.workspace import scout as rules

SECRET = "S3NTINEL-value-123"


def run(**more):
    return {"app": "link", "root": "apps/link", "command": "pnpm run dev", "source": "apps/link/README.md", "outcome": "needs_person",
            "written_at": 10, "commit": "abc", "signature": "v1", "prerequisites": [{"kind": "aws", "label": "login", "how": "aws sso login"}],
            "variables": [{"name": "A_VAR", "file": ".env.local"}], "known_errors": [{"kind": "missing_variable", "name": "A_VAR", "line": "x"}],
            "tried": [{"command": "pnpm run dev", "outcome": "missing_variable", "line": "x"}],
            "carry_files": [{"path": ".env.local", "holds": ["A_VAR"], "decision": "ask"}], "asks": ["a", "a", "b"], **more}


def test_merging_the_same_run_twice_changes_nothing_but_the_time():
    once = rules.merge(None, run())
    twice = rules.merge(once, run(written_at=20))
    assert {**twice, "written_at": 10} == once
    assert twice["asks"] == ["a", "b"]


def test_a_run_never_overwrites_the_persons_decision_about_a_file():
    decided = rules.merge(None, run(carry_files=[{"path": ".env.local", "decision": "no"}]))
    again = rules.merge(decided, run())  # the run says "ask" again
    assert again["carry_files"][0]["decision"] == "no" and rules.decision_for(again, ".env.local") == "no"


def test_a_value_never_survives_into_the_note_even_when_a_run_carries_one():
    out = rules.merge(None, run(known_errors=[{"kind": "x", "name": "n", "line": f"password={SECRET} and {SECRET}", "fix": SECRET}]),
                      secrets={SECRET})
    assert SECRET not in json.dumps(out) and "[redacted]" in json.dumps(out)


def test_the_note_is_stale_only_when_the_signature_differs():
    note = rules.merge(None, run())
    assert not rules.stale(note, "v1") and rules.stale(note, "v2") and not rules.stale(None, "v2")
    assert "STALE" in rules.brief(note, True) and "STALE" not in rules.brief(note, False)


def test_the_signature_follows_the_docs_the_scripts_and_the_env_example():
    base = rules.signature([("README.md", "run it")], {"package.json": {"dev": "a"}}, ["A"])
    assert base == rules.signature([("README.md", "run   it")], {"package.json": {"dev": "a"}}, ["A"])  # whitespace is not a change
    assert base != rules.signature([("README.md", "run it now")], {"package.json": {"dev": "a"}}, ["A"])
    assert base != rules.signature([("README.md", "run it")], {"package.json": {"dev": "b"}}, ["A"])
    assert base != rules.signature([("README.md", "run it")], {"package.json": {"dev": "a"}}, ["A", "B"])


def test_the_brief_names_variables_and_files_and_what_failed_and_nothing_else():
    text = rules.brief(rules.merge(None, run(sign_in="the test account", where_feature="/calculators")))
    for part in ("pnpm run dev", "A_VAR", ".env.local", "Tried and did not work", "the test account", "/calculators"):
        assert part in text


def test_attempts_are_bounded():
    assert [rules.attempts(x) for x in (6, "3", 0, -2, 500, "x", None)] == [6, 3, 1, 1, 20, 6, 6]


def test_the_notice_counts_what_needs_the_person():
    login = rules.merge(None, run(app="a", prerequisites=[{"kind": "aws", "label": "x", "state": "missing"}], carry_files=[]))
    file = rules.merge(None, run(app="b", prerequisites=[]))
    fine = rules.merge(None, run(app="c", outcome="runs", prerequisites=[], carry_files=[], asks=[]))
    said = rules.notice_text([login, file, fine])
    assert said == "Environment scout checked your apps: 1 needs a login, 1 needs .env.local in worktrees (approve?), 1 already runs."
    assert rules.notice_text([fine]) == ""  # nothing needs the person: no notice
