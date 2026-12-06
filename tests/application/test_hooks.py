"""The hook points and the example plugin, end to end: guards on a real stage move, events after commit,
and the model call chain."""

import sys
from pathlib import Path

import pytest

from tests.builders import clock, payload, sync, ticket
from pokepod import plugin_api as api
from pokepod.adapters.persistence.sqlite.board import SqliteBoardUnitOfWork
from pokepod.application.board.tickets import TicketCommands
from pokepod.application.events import EventBus
from pokepod.application.plugins.hooks import EventDelivery, InterceptedRunner
from pokepod.application.plugins.registry import Registry
from pokepod.application.plugins.testing import register
from pokepod.domain.board.errors import BoardError

EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "pokepod-example"


@pytest.fixture
def example():
    sys.path.insert(0, str(EXAMPLES))
    try:
        import pokepod_example
        return pokepod_example
    finally:
        sys.path.remove(str(EXAMPLES))


class Recorder:
    def __init__(self, priority=0, allowed=True, reason="", raises=None, name="r", order=None):
        self.priority, self.allowed, self.reason, self.raises, self.name = priority, allowed, reason, raises, name
        self.order = order if order is not None else []

    def check(self, proposal):
        self.order.append(self.name)
        if self.raises:
            raise self.raises
        return api.GuardDecision(allowed=self.allowed, reason=self.reason)


@pytest.fixture
def board(conn):
    sync(conn, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
    return conn


def commands(conn, guards=(), published=None):
    return TicketCommands(lambda: SqliteBoardUnitOfWork(conn), clock, EventBus(),
                          guards=lambda: list(guards),
                          publish_after_commit=(published.append if published is not None else (lambda e: None)))


def stage_of(conn, key="ABC-1"):
    return conn.execute("select stage from ticket where key = ?", (key,)).fetchone()[0]


# --- transition.guard -----------------------------------------------------------------------

def test_a_guard_can_refuse_a_move_and_the_reason_is_shown(board):
    cmds = commands(board, [Recorder(allowed=False, reason="needs a second approval")])
    before = stage_of(board)
    with pytest.raises(BoardError, match="needs a second approval"):
        cmds.move_stage("ABC-1", "in_dev", "dev", "start")
    assert stage_of(board) == before


def test_a_guard_that_raises_refuses_the_move(board):
    cmds = commands(board, [Recorder(raises=RuntimeError("db down"))])
    with pytest.raises(BoardError, match="could not check ABC-1"):
        cmds.move_stage("ABC-1", "in_dev", "dev", "start")
    assert stage_of(board) == "ready_for_dev"


def test_guards_run_lowest_priority_first(board):
    order = []
    guards = [Recorder(priority=20, name="late", order=order), Recorder(priority=1, name="early", order=order)]
    commands(board, guards).move_stage("ABC-1", "in_dev", "dev", "start")
    assert order == ["early", "late"]


def test_a_guard_that_allows_lets_the_move_through(board):
    commands(board, [Recorder(allowed=True)]).move_stage("ABC-1", "in_dev", "dev", "start")
    assert stage_of(board) == "in_dev"


def test_no_guard_is_checked_for_a_move_to_the_same_stage(board):
    order = []
    commands(board, [Recorder(order=order)]).move_stage("ABC-1", "ready_for_dev", "dev", "again")
    assert order == []


# --- item.transitioned after commit -----------------------------------------------------------

def test_a_committed_move_publishes_once_after_the_commit(board):
    published = []
    commands(board, published=published).move_stage("ABC-1", "in_dev", "dev", "start")
    assert len(published) == 1
    event = published[0]
    assert event.name == "item.transitioned" and event.workflow_id == "default"
    assert event.payload == {"key": "ABC-1", "from": "ready_for_dev", "to": "in_dev", "actor": "dev"}


def test_a_refused_move_publishes_nothing(board):
    published = []
    with pytest.raises(BoardError):
        commands(board, [Recorder(allowed=False)], published=published).move_stage("ABC-1", "in_dev", "dev", "x")
    assert published == []


def test_a_subscriber_that_fails_is_logged_and_the_others_still_run():
    seen, logged = [], []

    class Sub:
        def __init__(self, plugin, fn):
            self.plugin, self.handler = plugin, fn

    def boom(event):
        raise RuntimeError("slack is down")

    delivery = EventDelivery(lambda name: [Sub("slack", boom), Sub("usage", seen.append)], logged.append)
    delivery.publish(api.Event(name="item.transitioned", version=1, occurred_at=0))
    assert len(seen) == 1 and logged == ["slack failed on item.transitioned: slack is down"]


# --- model.around -----------------------------------------------------------------------------

class EchoRunner:
    def __init__(self):
        self.seen = []

    def complete(self, request):
        self.seen.append(request)
        return api.ModelResponse(text="ok")


def test_interceptors_wrap_the_call_outermost_first_and_may_change_the_request():
    trail = []

    class Wrap:
        def __init__(self, tag, priority):
            self.tag, self.priority = tag, priority

        def around(self, request, proceed):
            trail.append(f"{self.tag}-in")
            response = proceed(api.ModelRequest(system=request.system + f"/{self.tag}",
                                                messages=request.messages))
            trail.append(f"{self.tag}-out")
            return response

    runner = EchoRunner()
    chain = InterceptedRunner(runner, [Wrap("outer", 1), Wrap("inner", 2)])
    chain.complete(api.ModelRequest(system="s", messages=()))
    assert trail == ["outer-in", "inner-in", "inner-out", "outer-out"]
    assert runner.seen[0].system == "s/outer/inner"


def test_an_interceptor_can_answer_without_calling_the_model():
    class Cache:
        priority = 0

        def around(self, request, proceed):
            return api.ModelResponse(text="from cache")

    runner = EchoRunner()
    assert InterceptedRunner(runner, [Cache()]).complete(api.ModelRequest(system="s", messages=())).text == "from cache"
    assert runner.seen == []


# --- the example plugin uses every extension point --------------------------------------------

def test_the_example_plugin_registers_everything_it_declares(example):
    report = register(example.Example())
    reg = report.registry
    assert reg.provider("Greeter", "polite")().greet("x") == "hello, x"
    assert "example" in reg.commands
    assert reg.subscribers("item.transitioned")[0].plugin == "pokepod-example"
    assert reg.migrations[0].namespace == "pokepod-example"
    assert [h.plugin for h in reg.guards] == ["pokepod-example"]
    assert [h.plugin for h in reg.interceptors] == ["pokepod-example"]


def test_the_example_guard_refuses_its_bot_and_allows_people(example):
    guard = example.RequireReason()
    assert not guard.check(api.TransitionProposal(api.ItemRef("default", "A-1"), "a", "b", "example-bot")).allowed
    assert guard.check(api.TransitionProposal(api.ItemRef("default", "A-1"), "a", "b", "dev")).allowed


def test_the_example_migration_creates_its_own_table(example, tmp_path):
    import sqlite3
    from pokepod.adapters.persistence.sqlite import migrations
    reg = register(example.Example()).registry
    ns = migrations.Namespace("pokepod-example", tuple(migrations.Step(v, n, f) for v, n, f in reg.migrations[0].steps),
                              plugin=True)
    c = sqlite3.connect(str(tmp_path / "x.sqlite"), isolation_level=None)
    migrations.apply(c, [(ns, ns.steps[0])])
    assert c.execute("select count(*) from pokepod_example__notes").fetchone() == (0,)
    c.close()
