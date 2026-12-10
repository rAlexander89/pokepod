"""The gate that keeps background writers out of the database while it is rebuilt (a reinstall from Settings)."""

import threading

import pytest

from pokepod.application.maintenance import Busy, Maintenance
from pokepod.application.polling import Poller, Scheduler


def _poller(name, run):
    return Poller(name=name, label=name, run=run, minutes=lambda: 1, set_minutes=lambda v: None,
                  enabled=lambda: True, set_enabled=lambda v: None)


def test_work_is_refused_while_held_and_allowed_after():
    m = Maintenance()
    with m.hold():
        with m.working() as ok:
            assert ok is False
    with m.working() as ok:
        assert ok is True


def test_a_hold_waits_for_work_that_had_begun():
    m = Maintenance()
    started, release, held_at = threading.Event(), threading.Event(), []

    def work():
        with m.working() as ok:
            assert ok
            started.set()
            release.wait(5)

    t = threading.Thread(target=work)
    t.start()
    started.wait(5)

    def hold():
        with m.hold(wait=5):
            held_at.append("held")

    h = threading.Thread(target=hold)
    h.start()
    h.join(0.2)
    assert held_at == []  # still waiting for the work that was running
    release.set()
    h.join(5)
    t.join(5)
    assert held_at == ["held"]


def test_a_hold_that_cannot_get_the_work_to_finish_gives_up_and_holds_nothing():
    m = Maintenance()
    with m.working():
        with pytest.raises(Busy):
            with m.hold(wait=0.05):
                pass
        assert m.held is False


def test_the_scheduler_starts_nothing_while_held_and_a_run_begun_after_the_hold_is_skipped():
    ran = []
    s = Scheduler(clock=lambda: 1000.0, spawn=lambda work: work())
    s.add(_poller("a", lambda: ran.append("a")))
    with s.maintenance.hold():
        assert s.tick() == []
        assert s.run_now("a") is True  # asked for, spawned, but not run
    assert ran == []
    assert s.states["a"].running is False
    assert s.tick() == ["a"]
    assert ran == ["a"]
