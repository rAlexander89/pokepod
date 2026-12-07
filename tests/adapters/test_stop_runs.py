"""Ending the agent runs on one ticket: only a claude process with that ticket's run folder in its arguments."""

import signal
from pathlib import Path

import pytest

from pokepod.adapters.runner.stop import runs_on, stop_runs

RUNS = Path("/home/me/pokepod-runs")
PS = "\n".join([
    "  101 /Users/me/.local/bin/claude -p Ticket K-1 --mcp-config /home/me/pokepod-runs/runs/K-1/dev-1700/gateway.json --add-dir /w",
    "  102 claude -p Ticket K-1 --mcp-config /home/me/pokepod-runs/runs/K-1/qa-1701/gateway.json",
    "  103 claude -p Ticket K-10 --mcp-config /home/me/pokepod-runs/runs/K-10/dev-1700/gateway.json",
    "  104 /usr/bin/vim /home/me/pokepod-runs/runs/K-1/dev-1700/output.jsonl",
    "  105 python -m pokepod.entrypoints.gateway /home/me/pokepod-runs/runs/K-1/dev-1700/",
    "  106 claude -p Ticket K-1 --mcp-config /elsewhere/runs/K-1/dev-1/gateway.json",
    "garbage line",
])


def test_only_claude_processes_with_this_tickets_run_folder_are_found():
    assert runs_on(RUNS, "K-1", ps=lambda: PS) == [101, 102]   # not K-10, not an editor, not the gateway, not another runs dir
    assert runs_on(RUNS, "K-9", ps=lambda: PS) == []


def test_the_runs_are_asked_to_stop_then_killed_if_they_stay_up():
    sent = []
    stopped = stop_runs(RUNS, "K-1", ps=lambda: PS, kill=lambda pid, sig: sent.append((pid, sig)), wait=0.2,
                        alive=lambda pid: pid == 102)
    assert stopped == [101, 102]
    assert sent == [(101, signal.SIGTERM), (102, signal.SIGTERM), (102, signal.SIGKILL)]


def test_a_run_that_is_already_gone_is_not_an_error_and_a_ticket_with_no_runs_does_nothing():
    def gone(pid, sig):
        raise ProcessLookupError

    assert stop_runs(RUNS, "K-1", ps=lambda: PS, kill=gone, wait=0, alive=lambda pid: False) == [101, 102]
    sent = []
    assert stop_runs(RUNS, "K-9", ps=lambda: PS, kill=lambda *a: sent.append(a), wait=0) == [] and sent == []


def test_a_real_process_is_found_and_ended(tmp_path):
    """A process whose name is claude and whose arguments name the ticket's run folder, through the real ps and signals."""
    import shutil
    import subprocess
    import time
    if not shutil.which("bash") or not shutil.which("yes"):
        pytest.skip("needs bash and yes")
    runs = tmp_path / "runs-dir"

    def start(key):  # `yes` forever, named claude, with the run folder in its arguments (output discarded)
        return subprocess.Popen(["bash", "-c", 'exec -a claude yes "$0" > /dev/null', f"{runs}/runs/{key}/dev-1/gateway.json"])

    mine, other = start("K-7"), start("K-70")
    try:
        time.sleep(0.5)
        assert runs_on(runs, "K-7") == [mine.pid]
        assert stop_runs(runs, "K-7") == [mine.pid]
        assert mine.wait(timeout=5) is not None and other.poll() is None   # the other ticket's run is untouched
    finally:
        for p in (mine, other):
            if p.poll() is None:
                p.kill()
