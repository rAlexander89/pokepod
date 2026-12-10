"""Issue 130: one boot command, and a doctor check that `pokepod` is on the PATH."""
import argparse

from pokepod.entrypoints import cli


def test_serve_upgrades_then_serves_on_the_port_asked_for(tmp_path, monkeypatch):
    seen = {}
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    monkeypatch.setenv("POKEPOD_HOME", str(tmp_path))
    args = cli.build_parser().parse_args(["serve", "--port", "8123", "--db", str(tmp_path / "p.sqlite")])
    assert cli.cmd_serve(args) == 0
    assert seen["port"] == 8123 and seen["factory"] is True and (tmp_path / "p.sqlite").exists()


def test_serve_defaults_to_8000_and_opens_only_when_asked():
    a = cli.build_parser().parse_args(["serve"])
    assert a.port == 8000 and a.open is False and a.host == "127.0.0.1"


def test_the_path_check_gives_a_fix_when_pokepod_is_not_found(monkeypatch):
    import shutil
    monkeypatch.setattr(shutil, "which", lambda name: None)
    ok, note = cli._on_path()
    assert not ok and "pipx install" in note and "~/.local/bin" in note
    monkeypatch.setattr(shutil, "which", lambda name: "/x/bin/pokepod")
    assert cli._on_path() == (True, "/x/bin/pokepod")
