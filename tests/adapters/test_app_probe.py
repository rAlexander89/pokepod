"""Proving an app command: start it for real (a small Python server or script), wait, stop it."""
import shlex
import sys
import time
import urllib.request

from pokepod.adapters.env import app_probe

PY = shlex.quote(sys.executable)


def prove(tmp_path, command, **kw):
    return app_probe.prove(command, repo=str(tmp_path), shoot=lambda *_: "", **kw)


def test_a_server_that_answers_proves_the_command_and_is_stopped(tmp_path):
    out = prove(tmp_path, f"{PY} -m http.server {{port}} --bind 127.0.0.1", timeout=20)
    assert out["ok"] and out["state"] == "answered" and out["url"].startswith("http://127.0.0.1:")
    time.sleep(0.5)
    try:
        urllib.request.urlopen(out["url"], timeout=1).close()
        stopped = False
    except Exception:
        stopped = True
    assert stopped  # nothing is left running


def test_a_start_command_that_asks_a_question_fails_fast_with_its_text(tmp_path):
    began = time.time()
    out = prove(tmp_path, f"{PY} -c \"input('Stage name: ')\"", timeout=20)
    assert time.time() - began < 10  # stdin is closed, so it does not wait out the timeout
    assert not out["ok"] and "exited with code 1" in out["message"] and "Stage name:" in out["message"]
    assert "-c" in out["message"]  # the command that ran


def test_a_command_that_exits_says_the_code_and_shows_what_it_printed(tmp_path):
    out = prove(tmp_path, f"{PY} -c \"import sys; print('boom: no config'); sys.exit(3)\"", timeout=20)
    assert not out["ok"] and "exited with code 3" in out["message"] and "boom: no config" in out["message"]


def test_a_command_that_prints_nothing_and_never_listens_says_it_was_still_running(tmp_path):
    out = prove(tmp_path, f"{PY} -c \"import time; time.sleep(30)\"", timeout=1.5)
    assert not out["ok"] and out["state"] == "silent" and "still running" in out["message"] and "printed nothing" in out["message"]


def test_a_command_that_cannot_be_started_says_so(tmp_path):
    out = prove(tmp_path, "definitely-not-a-program --port {port}", timeout=5)
    assert not out["ok"] and "definitely-not-a-program" in out["message"]


def test_no_command_is_not_a_success(tmp_path):
    assert not prove(tmp_path, "  ")["ok"]
