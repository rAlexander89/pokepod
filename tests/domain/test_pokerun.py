"""The PokeRun plan's pure rules: what is in it, what an approval covers, and what changed."""

import pytest

from pokepod.domain.board.moves import may_move
from pokepod.domain.delivery import pokerun
from pokepod.domain.execution import command_policy
from pokepod.domain.shared import automation

BASE = {"ref": "main", "commit": "m" * 40}


def plan(head="h" * 40, passed=(("K-1", "a" * 40),), test_cmd="make test", edit=None, base=BASE):
    return pokerun.build(head=head, base=base, passed=list(passed), test_cmd=test_cmd, edit=edit)


def test_the_plan_lists_the_layers_and_the_configured_command():
    p = plan()
    assert p["layered"] == [{"key": "K-1", "commit": "a" * 40}] and not p["edited"]
    assert p["checks"] == [{"kind": "command", "command": "make test", "timeout": 3600, "network": True,
                            "source": "configured"}]
    assert plan(test_cmd="")["checks"] == []


def test_an_edit_changes_commands_and_layers_and_only_the_configured_one_stays_configured():
    edit = {"checks": [{"command": "make test"}, {"command": "make lint", "source": "configured"}], "left_out": ["K-1"]}
    p = plan(edit=edit)
    assert p["layered"] == [] and p["left_out"] == ["K-1"] and p["edited"]
    assert [c["source"] for c in p["checks"]] == ["configured", "you"]  # what was stored never decides
    assert not plan(edit={"checks": [{"command": "make test"}], "left_out": []})["edited"]


@pytest.mark.parametrize("changed,words", [
    (dict(head="2" * 40), "new commit"),
    (dict(passed=(("K-1", "a" * 40), ("K-2", "b" * 40))), "K-2 would now be merged in"),
    (dict(passed=()), "K-1 would no longer be merged in"),
    (dict(passed=(("K-1", "c" * 40),)), "K-1 has a new commit"),
    (dict(base={"ref": "main", "commit": "n" * 40}), "main moved"),
    (dict(test_cmd="make check"), "Command added: make check"),
])
def test_an_approval_goes_stale_when_what_it_covers_changes(changed, words):
    approved, now = plan(), plan(**changed)
    assert pokerun.state(approved, now) == "stale"
    assert any(words in c for c in pokerun.changes(approved, now))


def test_no_approval_is_needed_and_the_same_plan_is_approved():
    assert pokerun.state(None, plan()) == "needed" and pokerun.state(plan(), plan()) == "approved"


def test_the_approval_is_a_persons_locked_step_and_the_run_keeps_its_stored_id():
    assert automation.BY_ID["pokerun_approval"].locked and "pokerun_approval" not in automation.SWITCHABLE
    assert automation.BY_ID["pp_dev"].name == "PokeRun" and "pp_dev" in automation.AUTOPILOT
    ids = [s.id for s in automation.STEPS]
    assert ids.index("qa") < ids.index("pokerun_approval") < ids.index("pp_dev")
    with pytest.raises(ValueError):
        automation.choose("custom", ["pokerun_approval"])


def test_only_a_person_sends_a_qa_approved_ticket_back_to_qa():
    assert may_move("user", "qa_approved", "ready_for_qa")
    assert not may_move("harness", "qa_approved", "ready_for_qa") and not may_move("qa", "qa_approved", "ready_for_qa")


@pytest.mark.parametrize("command", ["git push origin main", "curl http://x", "make test | tee log", "sh -c ls",
                                     "cat ../secret", "make test > /tmp/x", "echo $HOME", "sudo make"])
def test_a_persons_command_still_obeys_the_rules_no_allowlist_lifts(command, tmp_path):
    with pytest.raises(command_policy.Denied):
        command_policy.person_plan(command, network=False, worktree=str(tmp_path), realpath=str)


def test_a_persons_plain_commands_are_allowed(tmp_path):
    steps = command_policy.person_plan("make lint && make test", network=True, worktree=str(tmp_path), realpath=str).steps
    assert [s.argv for s in steps] == [("make", "lint"), ("make", "test")] and all(s.network for s in steps)
