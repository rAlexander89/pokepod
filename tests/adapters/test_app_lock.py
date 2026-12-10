"""Apps with fixed addresses take turns, and the wait says who has the ports, for how long, and where this run stands."""
import os

import pytest

from pokepod.adapters.runner import app_lock
from pokepod.domain.execution.app_failure import AppBusy


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def lock(who, tmp_path, clock=None, pid=None):
    clock = clock or Clock()
    return app_lock.AppLock(who, where=tmp_path / "lock", clock=clock, sleep=clock.sleep, pid=pid), clock


def test_the_ports_are_free_when_nobody_holds_them(tmp_path):
    assert app_lock.status(tmp_path / "lock") == {"holder": None, "waiting": []}
    a, _ = lock("ABC-1 (qa)", tmp_path)
    a.acquire(wait=5)
    assert app_lock.status(tmp_path / "lock")["holder"]["who"] == "ABC-1 (qa)"
    a.release()
    assert app_lock.status(tmp_path / "lock")["holder"] is None


def test_a_run_that_waits_too_long_is_told_who_holds_the_ports_for_how_long_and_its_place(tmp_path):
    clock = Clock()
    first, _ = lock("ABC-1 (qa)", tmp_path, clock)
    first.acquire(wait=5)
    clock.now += 400  # the first run has had them a while
    second, _ = lock("ABC-2 (qa)", tmp_path, clock, pid=os.getpid())
    with pytest.raises(AppBusy) as e:
        second.acquire(wait=60)
    busy = e.value
    assert busy.holder["who"] == "ABC-1 (qa)" and 400 <= busy.holder["for"] < 500
    assert busy.waited >= 60 and busy.position == 1
    text = str(busy)
    assert "ABC-1 (qa)" in text and "6 s" not in text and "number 1 in the line" in text and "Nothing is wrong with the app" in text
    assert not list((tmp_path / "lock" / "waiting").glob("*.json")), "a run that gave up leaves no line behind"


def test_a_run_waiting_shows_in_the_status_and_takes_the_ports_when_they_are_freed(tmp_path):
    clock = Clock()
    first, _ = lock("ABC-1 (qa)", tmp_path, clock)
    first.acquire(wait=5)
    second, _ = lock("ABC-2 (dev)", tmp_path, clock)
    seen = {}

    def sleep(seconds):
        clock.now += seconds
        seen.setdefault("status", app_lock.status(tmp_path / "lock", clock))
        first.release()
    second._sleep = sleep
    second.acquire(wait=100)
    assert [w["who"] for w in seen["status"]["waiting"]] == ["ABC-2 (dev)"]
    assert app_lock.status(tmp_path / "lock", clock)["holder"]["who"] == "ABC-2 (dev)"
    assert app_lock.status(tmp_path / "lock", clock)["waiting"] == []


def test_a_holder_that_died_is_not_shown_as_holding(tmp_path):
    where = tmp_path / "lock"
    where.mkdir()
    (where / "holder.json").write_text('{"who": "ABC-9 (qa)", "pid": 2147483000, "since": 1}')
    assert app_lock.status(where)["holder"] is None


def test_the_wait_is_ten_minutes_unless_set(monkeypatch):
    assert app_lock.wait_seconds({}) == 600.0
    assert app_lock.wait_seconds({"POKEPOD_APP_LOCK_WAIT": "90"}) == 90.0
    assert app_lock.wait_seconds({"POKEPOD_APP_LOCK_WAIT": "soon"}) == 600.0
    assert app_lock.wait_seconds({"POKEPOD_APP_LOCK_WAIT": "-5"}) == 600.0
