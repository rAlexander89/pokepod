"""When an app Pokepod started may be stopped: only the very process that was written down, with its owner gone."""
from pokepod.domain.execution import leftovers as left
from pokepod.domain.execution.leftovers import Started

REC = Started(pid=500, began="Thu Dec 10 08:00:00 2026", command="make go", owner_pid=100, owner_began="Thu Dec 10 07:00:00 2026")
SAME = {"began": REC.began, "leader": True}


def test_the_same_process_whose_owner_is_gone_is_an_orphan():
    assert left.judge(REC, SAME, None) == left.ORPHAN
    assert left.judge(REC, SAME, "Thu Dec 10 09:30:00 2026") == left.ORPHAN  # the owner's pid was taken by another program


def test_the_same_process_whose_owner_is_still_there_is_owned():
    assert left.judge(REC, SAME, REC.owner_began) == left.OWNED


def test_a_pid_that_began_at_another_time_is_a_different_program_and_is_left_alone():
    assert left.judge(REC, {"began": "Thu Dec 10 09:00:00 2026", "leader": True}, None) == left.CHANGED


def test_a_process_that_does_not_lead_its_own_group_is_not_the_one_started():
    assert left.judge(REC, {"began": REC.began, "leader": False}, None) == left.CHANGED


def test_a_process_that_is_gone_is_gone():
    assert left.judge(REC, None, None) == left.GONE


def test_an_app_started_to_keep_running_is_never_an_orphan():
    kept = Started(**{**REC.as_dict(), "kind": left.DETACHED})
    assert left.judge(kept, SAME, None) == left.OWNED


def test_a_record_that_is_damaged_is_not_read():
    assert Started.of({"pid": "x"}) is None and Started.of({}) is None
    assert Started.of(REC.as_dict()) == REC
