"""#117 D5 on the Apps page: untracked registry logins and certificates are listed by name, decided one file at a time, and the
ones that are never carried are said so. No value is ever on the page."""
import subprocess

import pytest
from fastapi.testclient import TestClient

from pokepod.entrypoints.web.app import create_app
from tests import browser_app
from tests.builders import make_container

TOKEN = "npm_S3NTINEL_token_9f8e7d"


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo = browser_app.make(tmp_path / "repo")
    (repo / "apps/link").mkdir(parents=True, exist_ok=True)
    (repo / "apps/link/.npmrc").write_text(f"@acme:registry=https://npm.acme.test/\n//npm.acme.test/:_authToken={TOKEN}\n")
    (repo / "certs").mkdir()
    (repo / "certs/corp-ca.pem").write_text("-----BEGIN CERTIFICATE-----\nMIID\n-----END CERTIFICATE-----\n")
    (repo / "certs/server.pem").write_text("-----BEGIN PRIVATE KEY-----\nMIIB\n-----END PRIVATE KEY-----\n")
    (repo / ".env.production").write_text(f"DB=postgres://u:{TOKEN}@h/db\n")
    container = make_container(tmp_path, repo=repo, forge="", usage_prediction=False)
    monkeypatch.setenv("POKEPOD_CONFIG", str(container.config_path))
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins), base_url="http://127.0.0.1")
    return container, client, repo


def test_the_page_lists_each_file_by_name_with_what_an_agent_could_read_and_never_a_value(world):
    container, client, repo = world
    page = client.get("/settings/apps").text
    assert "Files ticket checkouts do not have" in page
    assert "apps/link/.npmrc" in page and "certs/corp-ca.pem" in page and "package registry login file" in page
    assert "//npm.acme.test/:_authToken" in page  # a name
    assert "read the token in it and act as you on the registry" in page
    assert TOKEN not in page
    assert "never carried" in page and "certs/server.pem" in page and "private key" in page
    assert ".env.production" in page and "production" in page


def test_a_yes_is_kept_and_reaches_the_next_checkout_as_a_link(world, tmp_path):
    container, client, repo = world
    done = client.post("/settings/apps/files", data={"path": "apps/link/.npmrc", "decision": "link"}, follow_redirects=False)
    assert done.status_code == 303 and "Saved" in done.headers["location"]
    assert container.config().agents.worktree_files == {"apps/link/.npmrc": "link"}
    assert "carried: link" in client.get("/settings/apps").text
    from pokepod.adapters.env import env_files
    tree = tmp_path / "tree"
    tree.mkdir()
    assert [d["path"] for d in env_files.carry(str(repo), str(tree), container.config().agents.worktree_files)] == ["apps/link/.npmrc"]
    assert (tree / "apps/link/.npmrc").is_symlink()


def test_a_private_key_a_production_file_or_a_stray_path_cannot_be_chosen(world):
    container, client, repo = world
    for path in ("certs/server.pem", ".env.production", "../../.ssh/id_rsa", "package.json"):
        r = client.post("/settings/apps/files", data={"path": path, "decision": "link"}, follow_redirects=False)
        assert "cannot be carried" in r.headers["location"].replace("%20", " ")
    assert not (container.config().agents.worktree_files or {})
    assert client.post("/settings/apps/files", data={"path": "apps/link/.npmrc", "decision": "everything"}, follow_redirects=False)
    assert not (container.config().agents.worktree_files or {})
