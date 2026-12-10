import subprocess

import pytest

from pokepod.entrypoints.cli import main


@pytest.fixture
def home(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "s"],
                   cwd=repo, check=True)
    monkeypatch.setenv("POKEPOD_DB", str(tmp_path / "p.sqlite"))
    monkeypatch.setenv("POKEPOD_CONFIG", str(tmp_path / "w.json"))
    assert main(["upgrade"]) == 0
    assert main(["link", "repo", "main", str(repo)]) == 0
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    return head


def test_add_list_and_results(home, capsys):
    assert main(["eval", "add", "--title", "Fix it", "--brief", "make it work", "--start", home,
                 "--test-cmd", "true", "--nature", "bug_fix"]) == 0
    assert main(["eval", "list"]) == 0
    out = capsys.readouterr().out
    assert "Fix it" in out and "1 case(s), 0 run(s)" in out
    assert main(["eval", "results"]) == 0
    assert "no runs yet" in capsys.readouterr().out


def test_a_bad_case_is_refused_with_a_reason(home, capsys):
    assert main(["eval", "add", "--title", "No text", "--brief", "", "--start", home]) == 2
    assert "needs a title and the task text" in capsys.readouterr().err


def test_run_spends_nothing_when_nobody_answers(home, capsys, monkeypatch):
    main(["eval", "add", "--title", "t", "--brief", "b", "--start", home, "--test-cmd", "true"])
    monkeypatch.setattr("builtins.input", lambda *_: (_ for _ in ()).throw(EOFError))
    assert main(["eval", "run", "--variant", "base", "--repeat", "1"]) == 0
    out = capsys.readouterr().out
    assert "1 run(s) of dev as 'base'" in out and "not run" in out



def test_share_with_nothing_to_share_says_so(home, capsys):
    main(["eval", "add", "--title", "t", "--brief", "b", "--start", home, "--test-cmd", "true"])
    assert main(["eval", "share"]) == 0
    assert "nothing to share" in capsys.readouterr().out


def test_outcomes_with_nothing_merged_says_so_and_reads_nothing(home, capsys):
    assert main(["outcomes", "check"]) == 0
    out = capsys.readouterr().out
    assert "0 check(s) made" in out and "no merged change with a Dev record is followed yet" in out
    assert main(["outcomes", "show"]) == 0


def test_results_show_what_dev_said_on_replays(home, capsys):
    main(["eval", "add", "--title", "t", "--brief", "b", "--start", home, "--test-cmd", "true"])
    import sqlite3, os
    from pokepod.adapters.persistence.sqlite.evals import SqliteEvals
    from pokepod.domain.execution import evals
    conn = sqlite3.connect(os.environ["POKEPOD_DB"])
    SqliteEvals(conn).add_result(evals.result(case_id=1, variant="base", model="claude-sonnet-5-5", changed_roles=[], passed=True,
                                              tokens={"new_input": 1, "output": 1, "cache_write": 0, "cache_read": 0}, seconds=1,
                                              report="found_bug"), "/r", 2)
    assert main(["eval", "results"]) == 0
    assert "Dev said: 1 found bug" in capsys.readouterr().out
