"""One scheduler: what is due runs, one at a time each, slower after failures, and a rate limit holds its group (issue 68)."""
import pytest

from pokepod.application.polling import Poller, Scheduler


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def poller(name, run=lambda: "ok", minutes=1, on=True, **more):
    kept = {"minutes": minutes, "on": on}
    return Poller(name=name, label=name, run=run, minutes=lambda: kept["minutes"],
                  set_minutes=lambda v: kept.update(minutes=v), enabled=lambda: kept["on"],
                  set_enabled=lambda v: kept.update(on=v), **more)


def scheduler(*pollers, spawn=lambda work: work()):
    built = Scheduler(clock=Clock(), spawn=spawn, spread=lambda: 0.0)
    for p in pollers:
        built.add(p)
    return built


def test_what_is_due_starts_most_urgent_first_and_again_after_its_interval():
    s = scheduler(poller("late", priority=3), poller("first", priority=0), poller("off", on=False),
                  poller("cannot", unavailable=lambda: "no token"))
    assert s.tick() == ["first", "late"]
    s.clock.now += 59
    assert s.tick() == []
    s.clock.now += 1
    assert s.tick() == ["first", "late"]


def test_a_slow_one_delays_nothing_and_never_runs_twice_at_once():
    held = []
    s = scheduler(poller("slow", priority=0), poller("quick", priority=1), spawn=held.append)
    assert s.tick() == ["slow", "quick"]
    held[1]()  # the quick one finishes while the slow one is still going
    s.clock.now += 3600
    assert s.tick() == ["quick"] and not s.run_now("slow")


def test_failures_wait_longer_and_a_rate_limit_holds_every_poller_of_its_group():
    def limited():
        raise RuntimeError("API rate limit exceeded")

    s = scheduler(poller("a", run=limited, group="github", priority=0), poller("b", group="github", priority=1),
                  poller("c"), spawn=lambda work: work())
    s.tick()
    assert s.states["a"].error and s.states["a"].next_run - s.clock.now == 120
    s.clock.now += 90
    assert s.tick() == ["c"]  # a and b share the GitHub allowance
    s.clock.now += 3600
    s.tick()
    assert s.states["a"].failures == 2 and s.states["a"].next_run - s.clock.now == 240


def test_two_pollers_cannot_share_a_name():
    with pytest.raises(ValueError):
        scheduler(poller("a"), poller("a"))
