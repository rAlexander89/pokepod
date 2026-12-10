"""The Apps page shows the Node version the repo asks for and missing packages, each with its fix."""
from tests.entrypoints.test_app_docs_flow import FakeProbe, world  # noqa: F401  (the fixture)


def machine(monkeypatch, node, installed):
    """What this machine says about Node and packages, through the probe the page was built with."""
    monkeypatch.setattr(FakeProbe, "node_version", lambda self: node, raising=False)
    monkeypatch.setattr(FakeProbe, "deps_installed", lambda self: installed, raising=False)


def test_the_apps_page_lists_the_wrong_node_and_the_missing_packages_with_the_fix(world, monkeypatch):  # noqa: F811
    container, client, repo = world
    (repo / "apps/link/.nvmrc").write_text("22\n")
    machine(monkeypatch, "v18.19.0", False)
    page = client.get("/settings/apps").text
    assert "The repo asks for Node 22, this machine has 18.19.0" in page
    assert "nvm use" in page and "apps/link/.nvmrc" in page
    assert "Dependencies are installed" in page and "pnpm install" in page


def test_a_matching_node_and_installed_packages_are_met(world, monkeypatch):  # noqa: F811
    container, client, repo = world
    (repo / "apps/link/.nvmrc").write_text("v22.3.0\n")
    machine(monkeypatch, "v22.3.0", True)
    page = client.get("/settings/apps").text
    assert "Node 22.3.0 matches v22.3.0" in page and "Dependencies are installed" in page
    assert "this machine has" not in page
