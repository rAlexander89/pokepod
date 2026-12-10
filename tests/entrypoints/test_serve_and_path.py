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


def test_the_path_fix_links_this_installs_own_script_and_names_the_command_without_backticks(monkeypatch):
    import os
    import shutil
    import sys
    monkeypatch.setattr(shutil, "which", lambda name: None)
    ok, note = cli._on_path()
    assert not ok and "the command pokepod" in note and "`pokepod`" not in note  # backticks would be spelled as a long command
    assert os.path.join(os.path.dirname(sys.executable), "pokepod") in note and "command -v python3" not in note


def test_serve_on_a_port_something_uses_says_so_and_never_prints_the_address(tmp_path, monkeypatch, capsys):
    import socket
    import uvicorn
    ran = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: ran.append(kw))
    monkeypatch.setenv("POKEPOD_HOME", str(tmp_path))
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = holder.getsockname()[1]
        args = cli.build_parser().parse_args(["serve", "--port", str(port), "--db", str(tmp_path / "p.sqlite")])
        assert cli.cmd_serve(args) == 1
    out = capsys.readouterr()
    assert "Pokepod is at" not in out.out and f"--port {port + 1}" in out.err and ran == []


def test_a_gateway_that_could_not_start_is_not_called_a_dropped_name():
    from pokepod import bootstrap
    assert "did not start" in bootstrap._dropped_text(["gateway"]) and "do not reach" not in bootstrap._dropped_text(["gateway"])
    assert bootstrap._dropped_text(["PATH", "HOME"]) == "PATH, HOME do not reach the gateway."
    assert bootstrap._dropped_text(["PATH"], long=True).endswith("the way an agent run starts it.")
