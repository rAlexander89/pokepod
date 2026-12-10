"""An install made by older Pokepod code, upgraded by the current code, loses nothing and every page still opens.

Each case checks out an older commit as a throwaway worktree, runs THAT code to make a database (a synced ticket), then runs
the current `pokepod upgrade` on it and loads pages. Slow (it makes worktrees); run before a release:
    pytest -m slow tests/test_upgrade_from_old.py
Add a commit here whenever a release changes how data is stored. Installs from before the rename (`wf`) are not supported.
"""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PAYLOAD = ROOT / "tests" / "fixtures" / "old_install_payload.json"
OLD = ["b73e444", "87d0df5", "2cbd390"]  # the rename, the issues 75-78 work, the problem reporter
PLUGINS = ["agents", "claude-code", "github", "jira", "pr-review"]

pytestmark = pytest.mark.slow

PAGES = r"""
import sys
from fastapi.testclient import TestClient
from pokepod.entrypoints.web.app import create_app
c = TestClient(create_app(), base_url="http://127.0.0.1")
bad = [p for p in ["/", "/sprints", "/sprints/ticket/ABC-1", "/setup", "/settings", "/settings/updates", "/settings/reinstall", "/evals"]
       if c.get(p).status_code >= 500]
print("bad:", bad)
sys.exit(1 if bad else 0)
"""
OLD_MAIN = "import sys; from pokepod.entrypoints.cli import main; sys.exit(main(sys.argv[1:]))"


def env_for(checkout: Path, data: Path) -> dict:
    paths = [str(checkout / "src")] + [str(checkout / "plugins" / "rAlexander89" / p) for p in PLUGINS]
    home = data / "home"
    home.mkdir(parents=True, exist_ok=True)
    return {**os.environ, "PYTHONPATH": os.pathsep.join(paths), "PYTHONDONTWRITEBYTECODE": "1", "POKEPOD_DB": str(data / "pokepod.sqlite"),
            "POKEPOD_CONFIG": str(data / "workflow.json"), "HOME": str(home), "POKEPOD_HOME": ""}


def run(env, cwd, *argv, code=OLD_MAIN):
    return subprocess.run([sys.executable, "-W", "ignore", "-c", code, *argv], env=env, cwd=cwd, capture_output=True, text=True, timeout=300)


@pytest.mark.parametrize("commit", OLD)
def test_an_install_from_that_commit_upgrades_with_its_data_and_pages_intact(commit, tmp_path):
    have = subprocess.run(["git", "cat-file", "-e", f"{commit}^{{commit}}"], cwd=ROOT, capture_output=True)
    if have.returncode != 0:
        pytest.skip(f"{commit} is not in this clone (a shallow one?)")
    old = tmp_path / "old"
    subprocess.run(["git", "worktree", "add", "--detach", str(old), commit], cwd=ROOT, check=True, capture_output=True)
    try:
        data = tmp_path / "data"
        data.mkdir()
        before = env_for(old, data)
        assert run(before, data, "upgrade").returncode == 0
        synced = run(before, data, "sync", str(PAYLOAD))
        assert synced.returncode == 0, synced.stderr
        db = data / "pokepod.sqlite"
        tickets = sqlite3.connect(db).execute("select count(*) from ticket").fetchone()[0]
        assert tickets >= 1

        now = env_for(ROOT, data)
        up = run(now, data, "upgrade", code="import sys; from pokepod.entrypoints.cli import main; sys.exit(main(sys.argv[1:]))")
        assert up.returncode == 0, up.stdout + up.stderr
        assert sqlite3.connect(db).execute("select count(*) from ticket").fetchone()[0] == tickets
        assert list(data.glob("*.bak-*")), "the upgrade should have backed up the old database first"

        pages = run(now, data, code=PAGES)
        assert pages.returncode == 0, pages.stdout + pages.stderr
        again = run(now, data, "upgrade")
        assert again.returncode == 0, again.stdout + again.stderr  # a second upgrade has nothing to do and still succeeds
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(old)], cwd=ROOT, capture_output=True)
