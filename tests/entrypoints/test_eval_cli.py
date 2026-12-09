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
