"""No test may start the real `claude`: it spends the developer's tokens.

A stand-in is put first on PATH for the whole run, before any app or background thread starts, so subprocesses and
loops that outlive their test get it too. It only fails.
"""

import os
import tempfile
from pathlib import Path

_BIN = Path(tempfile.mkdtemp(prefix="pokepod-no-claude-"))
(_BIN / "claude").write_text("#!/bin/sh\necho 'tests may not start the real claude' >&2\nexit 97\n")
(_BIN / "claude").chmod(0o755)
os.environ["PATH"] = f"{_BIN}{os.pathsep}{os.environ.get('PATH', '')}"


import pytest


@pytest.fixture(autouse=True)
def _no_background_loop(monkeypatch):
    """Every app starts a loop thread that never ends. Left running, the loops of earlier tests start jobs on their old
    temp boards and take later tests' webhook signals. A test that needs one calls `auto_loop.start` itself."""
    from pokepod.entrypoints.web import auto_loop
    monkeypatch.setattr(auto_loop, "start", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def _no_real_telemetry(monkeypatch):
    """No test may send a record to the real server, even one that says yes to sharing."""
    from pokepod import bootstrap

    def refuse(*args, **kwargs):
        raise AssertionError("tests may not send telemetry")

    monkeypatch.setattr(bootstrap, "post_json", refuse)
    monkeypatch.setattr(bootstrap, "fetch_token", refuse)
    monkeypatch.setattr(bootstrap, "register", refuse)
    monkeypatch.setattr(bootstrap, "deactivate", refuse)


@pytest.fixture(autouse=True)
def _no_real_release_lookup(monkeypatch):
    """No test may ask GitHub for the list of releases. A test of the lookup hands the adapter its own `urlopen`."""
    from pokepod.adapters.forge import github_releases

    def refuse(request, timeout):
        raise AssertionError("tests may not ask GitHub for releases")

    monkeypatch.setattr(github_releases, "_real_open", refuse)
