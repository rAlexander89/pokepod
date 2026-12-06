from pokepod.adapters.runner.run_lock import FileRunLock
from pokepod.application.harness.passes import PassService
from pokepod.application.settings import Settings


class FakeAgents:
    def __init__(self):
        self.calls = []

    def run(self, role, key, **kw):
        self.calls.append((role, key))
        return type("R", (), {"run": type("Run", (), {"exit_code": 0, "timed_out": False})()})()


class Log:
    def __init__(self):
        self.lines = []

    def log(self, m):
        self.lines.append(m)


def service(lock):
    agents, log = FakeAgents(), Log()
    return PassService(pipeline=None, commands=None, agents=agents, settings=Settings(), log=log,
                       run_lock=lock), agents, log


def test_a_second_run_on_the_same_ticket_does_not_start_while_one_is_in_progress(tmp_path):
    other_process = FileRunLock(tmp_path)
    assert other_process.acquire("LOCK-1")
    svc, agents, log = service(FileRunLock(tmp_path))
    res = svc.run_agent("qa", "LOCK-1")
    other_process.release("LOCK-1")
    assert res.run is None and agents.calls == []
    assert any("already in progress" in line for line in log.lines)


def test_a_run_goes_ahead_when_nothing_else_is_running_on_the_ticket_and_frees_it_after(tmp_path):
    svc, agents, _ = service(FileRunLock(tmp_path))
    svc.run_agent("qa", "LOCK-2")
    assert agents.calls == [("qa", "LOCK-2")]
    assert FileRunLock(tmp_path).acquire("LOCK-2")
