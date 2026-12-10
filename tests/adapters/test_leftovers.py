"""An app left running by a run that was killed hard is found and stopped; nothing else is. Real processes, real `ps`."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pokepod.adapters.env import app_start, leftovers
from pokepod.domain.execution.leftovers import DETACHED, SESSION, Started

SRC = str(Path(__file__).resolve().parents[2] / "src")
SLEEP = [sys.executable, "-c", "import time; time.sleep(120)"]


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip() not in ("", "Z")


def wait_until(check, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.1)
    return check()


@pytest.fixture
def started(tmp_path):
    procs = []

    def start(argv=SLEEP, new_session=True):
        p = subprocess.Popen(argv, start_new_session=new_session, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(p)
        return p
    yield start
    for p in procs:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            p.kill()
        p.wait()


def dead_owner():
    """A process that began and ended: its pid and the start time the system gave it."""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    began = leftovers.look(p.pid)["began"]
    p.kill()
    p.wait()
    return p.pid, began


def note(tmp_path, proc, owner=None, kind=SESSION):
    owner_pid, owner_began = owner or dead_owner()
    item = Started(pid=proc.pid, began=leftovers.look(proc.pid)["began"], command="make go", owner_pid=owner_pid,
                   owner_began=owner_began, kind=kind)
    with leftovers._Locked(tmp_path / "reg") as reg:
        reg.save([*reg.rows(), item])
    return item


def test_look_says_when_a_process_began_and_whether_it_leads_its_own_group(started):
    leader, follower = started(), started(new_session=False)
    assert leftovers.look(leader.pid)["leader"] is True and leftovers.look(leader.pid)["began"]
    assert leftovers.look(follower.pid)["leader"] is False
    assert leftovers.look(2 ** 22 + 12345) is None


def test_an_app_whose_owner_is_gone_is_found_and_stopped(started, tmp_path):
    app = started()
    note(tmp_path, app)
    assert [r.pid for r in leftovers.orphans(where=tmp_path / "reg")] == [app.pid]
    stopped = leftovers.stop(leftovers.orphans(where=tmp_path / "reg"), where=tmp_path / "reg", grace=3)
    assert [r.pid for r in stopped] == [app.pid]
    assert wait_until(lambda: not alive(app.pid))
    assert leftovers.orphans(where=tmp_path / "reg") == []


def test_an_app_whose_owner_is_still_running_is_left_alone(started, tmp_path):
    app, owner = started(), started()
    note(tmp_path, app, owner=(owner.pid, leftovers.look(owner.pid)["began"]))
    assert leftovers.orphans(where=tmp_path / "reg") == []
    assert leftovers.reap(where=tmp_path / "reg") == []
    assert alive(app.pid)


def test_a_pid_given_to_another_program_is_never_stopped(started, tmp_path):
    """The record says the process began at one time; the system says this pid began at another."""
    other = started()
    item = Started(pid=other.pid, began="Mon Jan  1 00:00:00 2001", command="make go", owner_pid=dead_owner()[0], owner_began="x")
    with leftovers._Locked(tmp_path / "reg") as reg:
        reg.save([item])
    assert leftovers.reap(where=tmp_path / "reg") == []
    assert alive(other.pid)
    assert leftovers.survey(where=tmp_path / "reg") == []  # the record of a program that is not ours is dropped


def test_a_process_that_is_not_a_group_leader_is_never_stopped(started, tmp_path):
    follower = started(new_session=False)
    item = Started(pid=follower.pid, began=leftovers.look(follower.pid)["began"], command="x", owner_pid=dead_owner()[0], owner_began="x")
    with leftovers._Locked(tmp_path / "reg") as reg:
        reg.save([item])
    assert leftovers.reap(where=tmp_path / "reg") == []
    assert alive(follower.pid)


def test_an_app_started_to_keep_running_is_not_stopped_even_with_its_owner_gone(started, tmp_path):
    app = started()
    note(tmp_path, app, kind=DETACHED)
    assert leftovers.reap(where=tmp_path / "reg") == []
    assert alive(app.pid)


def test_the_group_goes_with_the_leader(started, tmp_path):
    """An app that starts a server of its own: both end."""
    parent = started([sys.executable, "-c",
                      "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(120)']); time.sleep(120)"])
    time.sleep(0.5)
    kids = subprocess.run(["pgrep", "-g", str(parent.pid)], capture_output=True, text=True).stdout.split()
    assert len(kids) >= 2
    note(tmp_path, parent)
    leftovers.reap(where=tmp_path / "reg")
    assert wait_until(lambda: not any(alive(int(k)) for k in kids))


def test_a_record_that_cannot_be_written_never_fails_a_start(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("not a folder")
    assert leftovers.record(os.getpid(), "x", where=blocker / "sub") is False


def test_a_killed_gateway_leaves_its_app_and_the_next_start_stops_it(tmp_path, monkeypatch):
    """The real case: the process that started the app is killed with SIGKILL, so nothing stops the app."""
    reg = tmp_path / "reg"
    script = tmp_path / "gateway_stand_in.py"
    script.write_text(
        "import sys, os, time\n"
        f"sys.path.insert(0, {SRC!r})\n"
        "from pathlib import Path\n"
        "from pokepod.adapters.env import app_start\n"
        "fd = os.open(os.devnull, os.O_WRONLY)\n"
        "app = app_start.launch([sys.executable, '-c', 'import time; time.sleep(120)'], cwd=Path('.'), env=dict(os.environ), log_fd=fd)\n"
        "print(app.pid, flush=True)\n"
        "time.sleep(120)\n")
    env = {**os.environ, "POKEPOD_STARTED_DIR": str(reg)}
    gateway = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True, env=env)
    app_pid = int(gateway.stdout.readline())
    try:
        assert alive(app_pid)
        gateway.kill()  # SIGKILL: no handler runs
        gateway.wait()
        assert alive(app_pid), "the app outlives the process that started it, which is the problem"
        monkeypatch.setenv("POKEPOD_STARTED_DIR", str(reg))
        assert [r.pid for r in leftovers.orphans()] == [app_pid]
        assert [r.pid for r in leftovers.reap()] == [app_pid]
        assert wait_until(lambda: not alive(app_pid))
    finally:
        try:
            os.killpg(app_pid, signal.SIGKILL)
        except OSError:
            pass


def test_launching_through_app_start_writes_the_app_down_and_stopping_it_forgets_it(tmp_path, monkeypatch):
    fd = os.open(os.devnull, os.O_WRONLY)
    app = app_start.launch(SLEEP, cwd=tmp_path, env=dict(os.environ), log_fd=fd, key="ABC-1")
    try:
        [(r, verdict)] = leftovers.survey()
        assert (r.pid, r.key, verdict) == (app.pid, "ABC-1", "owned")  # this test process is its owner
        leftovers.forget(app.pid)
        assert leftovers.survey() == []
    finally:
        os.killpg(app.pid, signal.SIGKILL)
        app.wait()
        os.close(fd)


def test_two_installs_on_one_machine_keep_separate_records(tmp_path, monkeypatch):
    for var in ("POKEPOD_HOME", "POKEPOD_STARTED_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("POKEPOD_DB", str(tmp_path / "one" / "pokepod.sqlite"))
    one = leftovers.folder()
    monkeypatch.setenv("POKEPOD_DB", str(tmp_path / "two" / "pokepod.sqlite"))
    two = leftovers.folder()
    assert one != two and one.parent == two.parent  # both in the temp folder, each named for its own database
    monkeypatch.setenv("POKEPOD_DB", str(tmp_path / "one" / "pokepod.sqlite"))
    assert leftovers.folder() == one  # and the same install finds its own again


def test_the_home_and_the_explicit_folder_still_win(tmp_path, monkeypatch):
    monkeypatch.delenv("POKEPOD_STARTED_DIR", raising=False)
    monkeypatch.setenv("POKEPOD_HOME", str(tmp_path / "h"))
    assert leftovers.folder() == tmp_path / "h" / "started"
    monkeypatch.setenv("POKEPOD_STARTED_DIR", str(tmp_path / "x"))
    assert leftovers.folder() == tmp_path / "x"
