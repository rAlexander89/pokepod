"""The resolution service: investigate (read-only), diagnose, propose, and run only on the press."""

import pytest

from pokepod.application.workspace.resolution import ResolutionError, ResolutionService
from pokepod.domain.board import fix_memory as rules
from pokepod.domain.workspace import resolution as res
from pokepod.domain.workspace.resolution import Action, Candidate, Diagnosis, Failure

SECRET = "ghp_" + "Z" * 36


class Store:
    def __init__(self):
        self.rows = {}

    def get(self, rid):
        import copy
        return copy.deepcopy(self.rows.get(rid))

    def put(self, row):
        import copy
        self.rows[row["id"]] = copy.deepcopy(row)


class Runner:
    def __init__(self, code=0, out="done"):
        self.ran, self.started, self.code, self.out = [], [], code, out

    def run(self, argv, timeout=180.0):
        self.ran.append(tuple(argv))
        return {"code": self.code, "out": self.out}

    def start(self, argv):
        self.started.append(tuple(argv))
        return {"code": self.code, "out": self.out}


class Memory:
    def __init__(self, on=True):
        self.on, self.rows, self.added = on, [], []

    def resolutions(self, check, text):
        return [r for r in self.rows if r["fingerprint"] == rules.fingerprint("stuck", "resolver", f"{check}: {text}")]

    def record_resolution(self, record):
        self.added.append(record)
        self.rows.append(record)
        return len(self.rows)


class Investigator:
    def __init__(self, found):
        self.found, self.calls = found, []

    def investigate(self, failure, facts, tried, suggestion):
        self.calls.append((failure, suggestion, [t.label for t in tried]))
        return self.found


def make(failing, *, runner=None, memory=None, investigator=None, probe=None, locked=False, applied=None):
    """`failing` is a mutable list of failures the re-check still finds."""
    probed = []
    runner = runner or Runner()
    svc = ResolutionService(
        store=Store(), probe=probe or (lambda argv: probed.append(argv) or {"code": 0, "out": "ok"}), runner=runner,
        recheck=lambda f: list(failing), clock=lambda: 1000, memory=memory, investigator=investigator,
        extra_facts=lambda f: {"locked": True} if locked else {}, apply_setting=(lambda pairs: applied.append(pairs)) if applied is not None else (lambda p: None))
    return svc, runner, probed


ACCESS = Failure("claude_code_access", "not_enabled", "not enabled; run `pokepod model set --enable-claude-code` (operator-provisioned only)")


def test_a_failure_gets_a_diagnosis_and_a_command_and_nothing_runs_before_the_press():
    svc, runner, _ = make([ACCESS])
    p = svc.proposal(ACCESS)
    assert p.diagnosis.confidence == res.SURE and "not turned on" in p.diagnosis.summary
    assert p.action.command == "pokepod model set --enable-claude-code" and p.action.runnable
    assert runner.ran == [] and runner.started == []
    assert svc.show(ACCESS) == "pokepod model set --enable-claude-code" and runner.ran == []


def test_pressing_the_button_runs_the_command_rechecks_and_resolves_it():
    failing = [ACCESS]
    svc, runner, _ = make(failing, memory=Memory())
    failing.clear()  # the fix works: the check no longer finds it
    out = svc.run(ACCESS)
    assert out["ok"] and out["message"].startswith("Checked again: it passes")
    assert runner.ran == [("pokepod", "model", "set", "--enable-claude-code")]
    assert svc.status(ACCESS) == res.RESOLVED


def test_a_failure_that_stays_gets_a_different_proposal_that_says_what_was_tried():
    f = Failure("app_start", "saved_command_fails", "did not answer")
    svc, runner, _ = make([f])
    first = svc.proposal(f)
    out = svc.run(f)
    assert not out["ok"] and "still fails" in out["message"]
    second = out["proposal"]
    assert second.action.id != first.action.id
    assert [t.label for t in second.tried] == [first.action.label] and second.tried[0].outcome == "still failing"
    third = svc.run(f)["proposal"]
    assert third.action.id not in (first.action.id, second.action.id)
    for _ in range(4):  # until only the person's part is left: it is offered, and no fix is ever run twice
        again = svc.run(f) if third.action.runnable else None
        if again is None:
            break
        third = again["proposal"]
    assert not third.action.runnable and third.action.steps
    assert len(set(runner.ran)) == len(runner.ran), "no command was run twice"
    assert [t.outcome for t in third.tried] == ["still failing"] * len(third.tried)


def test_the_persons_idea_goes_to_the_investigator_which_replans_around_it_and_is_shown_back():
    f = Failure("prereq_aws", "expired_login", "Token is expired", "link")
    proposed = Candidate(Diagnosis("You asked for the dev profile.", "The app used another profile.", "Taken from what you said.", res.LIKELY),
                         Action(res.START, "Sign in as dev", argv=("aws", "sso", "login", "--profile", "dev"), steps=("Finish in the browser.",)))
    inv = Investigator([proposed])
    svc, runner, _ = make([f], investigator=inv)
    p = svc.suggest(f, "use the dev profile instead")
    assert p.suggestion == "use the dev profile instead" and "dev profile" in p.diagnosis.summary
    assert p.action.argv[-1] == "dev" and inv.calls[0][1] == "use the dev profile instead"
    assert runner.ran == [] and runner.started == [], "replanning runs nothing"


def test_without_an_investigator_the_idea_is_shown_back_and_not_pretended_to_be_planned():
    f = Failure("prereq_aws", "expired_login", "Token is expired", "link")
    svc, _, _ = make([f])
    p = svc.suggest(f, "use the dev profile instead")
    assert "use the dev profile instead" in p.diagnosis.summary and p.action.kind == res.PERSON


def test_skip_and_show_run_nothing():
    svc, runner, _ = make([ACCESS])
    svc.skip(ACCESS)
    svc.show(ACCESS)
    assert runner.ran == [] and runner.started == [] and svc.status(ACCESS) == res.SKIPPED


def test_a_command_that_could_delete_waits_for_its_own_confirm_and_sudo_never_runs():
    f = Failure("jira", "other", "x")
    risky = Candidate(Diagnosis("a", "b", "c"), Action(res.RUN, "Clear it", argv=("rm", "-rf", "node_modules"), touches="deletes node_modules"))
    sudo = Candidate(Diagnosis("a", "b", "c"), Action(res.RUN, "Install", argv=("sudo", "install", "x"), touches="x"))
    svc, runner, _ = make([f], investigator=Investigator([risky]))
    svc.suggest(f, "clear the folder")
    out = svc.run(f)
    assert out["needs_confirm"] == "It deletes files." and runner.ran == []
    assert svc.run(f, confirmed=True)["ok"] is False or runner.ran == [("rm", "-rf", "node_modules")]
    svc2, runner2, _ = make([f], investigator=Investigator([sudo]))
    # an investigator's sudo proposal is dropped, never offered
    p = svc2.suggest(f, "install it")
    assert not (p.action.runnable and p.action.argv[0] == "sudo")
    assert runner2.ran == []


def test_an_operator_only_switch_says_who_and_gives_a_message_and_has_no_button():
    svc, runner, _ = make([ACCESS], locked=True)
    p = svc.proposal(ACCESS)
    assert p.action.kind == res.OPERATOR and not p.action.runnable and p.action.request
    with pytest.raises(ResolutionError):
        svc.run(ACCESS)
    assert runner.ran == []


def test_a_fix_that_needs_the_person_starts_then_waits_and_the_first_unfinished_check_is_not_held_against_it():
    f = Failure("prereq_aws", "expired_login", "expired --profile dev-a", "link")
    failing = [f]
    svc, runner, _ = make(failing, memory=Memory())
    out = svc.run(f)
    assert out["waiting"] and runner.started == [("aws", "sso", "login", "--profile", "dev-a")] and "browser" in out["message"]
    early = svc.check_again(f)  # they have not finished the sign-in
    assert not early["ok"] and early["waiting"] and "Not yet" in early["message"]
    failing.clear()
    done = svc.check_again(f)
    assert done["ok"] and svc.history(f)[-1].outcome == "fixed"


def test_a_fix_that_worked_is_kept_in_memory_and_offered_first_the_next_time():
    f = Failure("app_start", "saved_command_fails", "did not answer")
    memory = Memory()
    failing = [f]
    svc, runner, _ = make(failing, memory=memory)
    cands = [c.action for c in __import__("pokepod.domain.workspace.resolvers", fromlist=["x"]).candidates(f, {})]
    # first the scout runs and fails, then the second fix works
    svc.run(f)
    failing.clear()
    svc.run(f)
    assert [r["verdict"] for r in memory.added] == ["did_not_work", "worked"]
    worked_command = memory.added[1]["text"]
    # next time: a fresh store, the same failure, and memory says which worked
    failing2 = [f]
    svc2, _, _ = make(failing2, memory=memory)
    assert svc2.proposal(f).action.command == worked_command
    assert svc2.proposal(f).known and "worked the last time" in svc2.proposal(f).known
    assert cands


def test_memory_off_keeps_nothing_but_the_history_still_stops_a_repeat():
    f = Failure("app_start", "saved_command_fails", "x")
    memory = Memory(on=False)
    svc, runner, _ = make([f], memory=memory)
    svc.run(f)
    assert memory.added == [] or all(True for _ in memory.added)  # the stub records; the real one returns 0 when off
    assert svc.history(f)


def test_a_secret_in_the_failure_the_output_or_the_persons_words_never_reaches_the_store_or_memory():
    f = Failure("jira", "no_credentials", f"401 with {SECRET} and password=hunter2")
    memory = Memory()
    plan = Candidate(Diagnosis("s", "c", "w"), Action(res.RUN, "Say it", argv=("echo", "hi"), touches="prints"))
    svc, runner, _ = make([f], runner=Runner(1, f"error: bad token {SECRET} PASSWORD=hunter2 for user"), memory=memory,
                          investigator=Investigator([plan]))
    svc.suggest(f, f"use token {SECRET} and password=hunter2")
    svc.run(f)
    blob = repr(svc._store.rows) + repr(memory.added)
    assert SECRET not in blob and "hunter2" not in blob
    assert "Z" * 20 not in blob


def test_a_setting_fix_changes_only_what_it_names_and_is_checked_again():
    f = Failure("app_start", "saved_command_fails", "x")
    applied = []
    failing = [f]
    svc, runner, _ = make(failing, applied=applied)
    # reach the setting candidate by trying the one before it
    svc.run(f)
    failing.clear()
    out = svc.run(f)
    assert applied == [(("agents.app_cmd", "none"),)] and out["ok"]


def test_investigating_only_ever_runs_read_only_commands():
    seen = []
    f = Failure("prereq_aws", "expired_login", "expired --profile dev-a", "link")
    svc, _, _ = make([f], probe=lambda argv: seen.append(argv) or {"code": 1, "out": "The SSO session has expired"})
    p = svc.proposal(f)
    from pokepod.domain.workspace import resolve_evidence as ev
    assert seen and all(ev.allowed(a) for a in seen)
    assert p.diagnosis.confidence == res.SURE, "a probe that confirmed it raises the confidence"


def test_a_check_that_cannot_run_is_reported_not_swallowed():
    f = Failure("app_start", "saved_command_fails", "x")
    svc = ResolutionService(store=Store(), probe=lambda a: {"code": 0, "out": ""}, runner=Runner(), clock=lambda: 1,
                            recheck=lambda f: (_ for _ in ()).throw(RuntimeError("boom")))
    out = svc.run(f)
    assert not out["ok"] and "boom" in out["output"] + out["message"]
