"""Defects from the earlier reports: the daily outcomes check, the scout counting as an agent run, and the shared pieces."""
from fastapi.testclient import TestClient

from pokepod.application.delivery.outcomes import OutcomeTracker
from pokepod.application.harness.inflight import RUNS
from pokepod.entrypoints.web.app import create_app
from tests.builders import make_container, make_repo, payload, sync, ticket


def build(tmp_path):
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"))
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1")]))
    app = create_app(container.config_path, container.db_path, plugins=container.plugins)
    return container, TestClient(app, base_url="http://127.0.0.1")


def test_the_outcomes_check_is_a_poller_that_runs_once_a_day_and_can_be_turned_off(tmp_path, monkeypatch):
    container, client = build(tmp_path)
    rows = {r["name"]: r for r in container.scheduler().rows()}
    assert rows["outcomes"]["minutes"] == 1440 and rows["outcomes"]["on"] is True and not rows["outcomes"]["why_not"]
    assert "merged lines in git" in client.get("/settings").text
    made = []
    monkeypatch.setattr(OutcomeTracker, "check", lambda self: made.append(1) or 2)
    assert container.scheduler().run_now("outcomes")
    for _ in range(50):  # it runs on a thread of its own
        if container.scheduler().states["outcomes"].result:
            break
        import time
        time.sleep(0.05)
    assert made == [1] and container.scheduler().states["outcomes"].result == "2 check(s) made"
    client.post("/settings/polling", data={"name": "outcomes", "minutes": "1440"})  # no "on": turned off
    assert container.config().agents.polling["outcomes"] == {"minutes": 1440, "on": False}
    assert "outcomes" not in container.scheduler().tick()


def test_the_scout_slot_is_one_of_the_agent_runs_in_flight_under_the_same_limits(tmp_path):
    container, _ = build(tmp_path)
    assert RUNS.pairs() == []
    release, why = container._scout_slot()
    assert why == "" and [r for r, _ in RUNS.pairs()] == ["scout"]
    other, why = container._scout_slot()  # one scout run for the repo at a time
    assert other is None and "already has a run in flight" in why
    from pokepod.domain.shared.concurrency import Limits
    run, why = RUNS.begin("dev", "ABC-1", Limits(total=1), 1.0)  # and with the default of one run in flight, a dev run waits
    assert run is None and "1 of 1 runs in flight" in why
    release()
    assert RUNS.pairs() == []
