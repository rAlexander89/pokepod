"""Several linked repos: which one a ticket is worked in and why, and that its branch, tests, PokeRun and pull request
all stay in that repo. Real git repositories; only the agent and the forge are stand-ins."""
import os

import pytest

from pokepod.adapters.config import workspace as cfgmod
from pokepod.bootstrap import Overrides
from pokepod.domain.delivery.branches import branch_for
from pokepod.domain.workspace import ticket_repo
from pokepod.domain.workspace.config import ConfigError
from tests.builders import board_over, git, make_container, make_repo, payload, sync, ticket

REPOS = [("api", "api"), ("infra", "acme-tf"), ("web", "web-app")]


@pytest.mark.parametrize("given, name, how", [
    (dict(text="Add a column"), "api", "default"),
    (dict(text="Change acme-tf for the new bucket"), "infra", "text"),
    (dict(text="The web-app and the infra both change"), "api", "default"),
    (dict(labels=["Infra-Change"], label_map={"infra-change": "infra"}, text="in web-app"), "infra", "label"),
    (dict(chosen="web", labels=["x"], label_map={"x": "infra"}), "web", "chosen"),
    (dict(pinned="infra", chosen="web"), "infra", "started"),
    (dict(pinned="gone"), "gone", "unlinked"),
])
def test_the_rules_in_order(given, name, how):
    found = ticket_repo.choose(REPOS, **given)
    assert (found.name, found.how) == (name, how) and found.reason


def test_one_repo_is_always_that_repo():
    assert ticket_repo.choose(REPOS[:1], pinned="gone", chosen="web", text="infra").name == "api"


def test_the_label_lines_a_person_types():
    assert ticket_repo.parse_label_map("infra = infra\n\n front=web ", ["web", "infra"]) == {"infra": "infra", "front": "web"}
    for bad in ("infra", "infra = nowhere"):
        with pytest.raises(ValueError):
            ticket_repo.parse_label_map(bad, ["infra"])


class World:
    def __init__(self, tmp_path):
        self.api = make_repo(tmp_path / "api")
        self.infra = make_repo(tmp_path / "acme-tf")
        (self.infra / "Makefile").write_text("test:\n\t@echo infra tests\n")
        git(["add", "-A"], self.infra)
        git(["commit", "-q", "-m", "tests"], self.infra)
        self.container = make_container(tmp_path, repo=self.api, test_cmd="make api-tests", overrides=Overrides())
        c = self.container.config()
        c.add_repo("infra", str(self.infra), remote="acme/infra", forge="github")
        self.container.save_config(c)
        with board_over(self.container.db_path) as b:
            sync(b.conn, payload(tickets=[ticket("ABC-1"), ticket("ABC-2", labels=["terraform"])]))

    def settings(self):
        return self.container.settings()

    def workspace(self, session):
        return session.workspace(self.settings())

    def heads(self, key):
        out = []
        for repo in (self.api, self.infra):
            if git(["branch", "--list", branch_for(key)], repo):
                out.append(repo.name)
        return out


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    w.container.set_repo_labels("terraform = infra")
    return w


def test_a_ticket_gets_its_branch_in_its_repo_and_stays_there(world):
    with world.container.session() as s:
        ws = world.workspace(s)
        ws.ensure_worktree("ABC-1")
        ws.ensure_worktree("ABC-2")
    assert world.heads("ABC-1") == ["api"] and world.heads("ABC-2") == ["acme-tf"]
    view = world.container.ticket_repo_view("ABC-2")
    assert (view["name"], view["locked"]) == ("infra", True)
    world.container.set_repo_labels("terraform = app")  # the rules change: started work does not move
    assert world.container.ticket_repo_view("ABC-2")["name"] == "infra"
    with pytest.raises(ConfigError, match="started in infra"):
        world.container.choose_ticket_repo("ABC-2", "app")


def test_the_persons_choice_sticks_and_can_be_taken_back(world):
    assert world.container.ticket_repo_view("ABC-1")["name"] == "app"
    assert world.container.choose_ticket_repo("ABC-1", "infra") == "infra"
    view = world.container.ticket_repo_view("ABC-1")
    assert (view["name"], view["reason"], view["locked"]) == ("infra", "you chose it for this ticket", False)
    assert world.container.choose_ticket_repo("ABC-1", "") == "app"


def test_the_other_repo_has_its_own_commands_and_none_of_the_first_repos(world):
    s = world.settings()
    assert s.for_repo("app") is s
    other = s.for_repo("infra")
    assert (other.test_cmd, other.app_cmd, other.apps) == ("make test", "", ())
    world.container.set_repo_commands("infra", test_cmd="terraform validate", install_cmd="none")
    other = world.settings().for_repo("infra")
    assert (other.test_cmd, other.install_cmd) == ("terraform validate", "")


def test_the_pokerun_and_the_pull_request_use_the_tickets_repo(world):
    with world.container.session() as s:
        ws = world.workspace(s)
        for key in ("ABC-1", "ABC-2"):
            tree = ws.ensure_worktree(key)
            (tree / f"{key}.txt").write_text("done\n")
            git(["add", "-A"], tree)
            git(["commit", "-q", "-m", key], tree)
        for key in ("ABC-1", "ABC-2"):
            for stage in ("in_dev", "ready_for_qa", "qa_approved"):
                s.conn.execute("update ticket set stage = ? where key = ?", (stage, key))
        s.conn.commit()
        run = s.integration(world.settings())
        first, second = run.plan("ABC-1", world.settings().test_cmd), run.plan("ABC-2", world.settings().test_cmd)
        assert [c["command"] for c in second["checks"]][-1] == "make test"
        assert [c["command"] for c in first["checks"]][-1] == "make api-tests"
        # each is built on its own repo's main, one after the other, in the one PokeRun checkout
        for key in ("ABC-2", "ABC-1", "ABC-2"):
            built = ws.build_pp_dev(key, [])
            assert not built.files
            checkout = world.settings().runs_dir / "worktrees" / "pp-dev"
            assert (checkout / f"{key}.txt").exists() and (checkout / "Makefile").exists() == (key == "ABC-2")
        publish = s.publish(world.settings())
        assert publish._target_of("ABC-2").project == "acme/infra" and publish._target_of("ABC-1").project == "acme/app"


def test_a_repo_that_was_unlinked_is_said_not_swapped(world):
    with world.container.session() as s:
        world.workspace(s).ensure_worktree("ABC-2")
        s.tickets.record_note("ABC-2", "harness", ticket_repo.PINNED, "infra")
    c = world.container.config()
    c.add_repo("web", str(world.api))
    c.remove_repo("infra")
    world.container.save_config(c)
    view = world.container.ticket_repo_view("ABC-2")
    assert view["missing"] == "infra" and "no longer linked" in view["reason"]


def test_one_linked_repo_has_a_plain_workspace_and_an_unchanged_config(tmp_path):
    from pokepod.adapters.workspace.git import GitWorkspace
    container = make_container(tmp_path, repo=make_repo(tmp_path / "only"))
    with container.session() as s:
        assert type(s.workspace(container.settings())) is GitWorkspace
    assert container.ticket_repo_view("ABC-1") is None
    saved = container.config_path.read_text()
    assert "repo_labels" not in saved and "repo_commands" not in saved


def test_an_agent_run_happens_in_the_tickets_repo_with_that_repos_commands(world, tmp_path):
    from pokepod.application.execution.agent import AgentRunService
    seen = {}

    def run(self, role, key, **given):
        seen[key] = given["test_cmd"], given["app_cmd"]
        seen[key + " tree"] = self._workspace.ensure_worktree(key)
        raise RuntimeError("stop here")

    original, AgentRunService.run = AgentRunService.run, run
    try:
        for key in ("ABC-1", "ABC-2"):
            with world.container.session() as s, pytest.raises(RuntimeError):
                s.passes(world.settings()).run_agent("dev", key)
    finally:
        AgentRunService.run = original
    assert seen["ABC-1"][0] == "make api-tests" and seen["ABC-2"] == ("make test", "")
    assert (seen["ABC-2 tree"] / "Makefile").exists() and not (seen["ABC-1 tree"] / "Makefile").exists()
    install, build = world.container.checkout_commands(seen["ABC-2 tree"])
    assert build == ()
    c = world.container.config()
    c.set_project_commands(install_cmd="pnpm install")
    world.container.save_config(c)
    assert world.container.checkout_commands(seen["ABC-1 tree"])[0] == "pnpm install"
    assert world.container.checkout_commands(seen["ABC-2 tree"])[0] != "pnpm install"


def test_the_pages_show_the_repo_and_change_it(world):
    from fastapi.testclient import TestClient
    from pokepod.entrypoints.web.app import create_app
    client = TestClient(create_app(world.container.config_path, world.container.db_path, plugins=world.container.plugins),
                        base_url="http://127.0.0.1")
    page = client.get("/sprints/ticket/ABC-2").text
    assert 'id="ticket-repo"' in page and "the label terraform is mapped to it" in page
    page = client.post("/sprints/ticket/ABC-1/repo", data={"repo": "infra"}).text
    assert "ABC-1 is worked in infra." in page and "you chose it for this ticket" in page
    assert "The repo this ticket is worked in" in client.get("/agents/board").text
    assert "Which repo a ticket uses" in client.get("/links").text
    assert "write each line as label = repo" in client.post("/links/repo/labels", data={"labels": "oops"}).text
    assert "pytest -q" in client.post("/links/repo/run-commands", data={"name": "infra", "test_cmd": "pytest -q"}).text


def test_repos_beside_a_linked_one_are_offered_and_ticked_ones_are_linked(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from pokepod.entrypoints.web.app import create_app
    monkeypatch.setenv("HOME", str(tmp_path))
    code = tmp_path / "code"

    def repo(name, remote=""):
        path = make_repo(code / name)
        if remote:
            git(["remote", "add", "origin", remote], path)
        return path

    app = repo("shop", "git@github.com:acme/shop.git")
    repo("shop-tf", "git@github.com:acme/shop-tf.git")
    repo("shop-copy", "git@github.com:acme/shop.git")
    repo("notes")
    git(["worktree", "add", "-q", str(code / "shop-tree"), "-b", "x"], app)
    container = make_container(tmp_path, repo=app)
    offered = container.nearby_repos()
    assert [(r["name"], r["forge"]) for r in offered] == [("shop-tf", "github"), ("notes", "")]
    assert offered[0]["why"] == "same organization, acme"

    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins),
                        base_url="http://127.0.0.1", follow_redirects=False)
    page = client.get("/setup/repos").text
    assert 'id="repo-nearby"' in page and offered[0]["path"] in page
    form = {"forge_app": "github", "near_0": offered[0]["path"], "near_forge_0": "github", "near_1": offered[1]["path"]}
    assert "Choose the source control for notes" in client.post("/setup/repos/save", data=form).text
    assert [r.name for r in container.config().repos] == ["app"]
    r = client.post("/setup/repos/save", data={**form, "near_forge_1": "local",
                                              "new_name": "extra", "new_path": str(repo("extra")), "new_forge": "local"})
    assert r.status_code == 303 and r.headers["location"].startswith("/setup/repos")
    linked = {r.name: (r.forge, r.remote) for r in container.config().repos}
    assert linked == {"app": ("github", "acme/app"), "shop-tf": ("github", "acme/shop-tf"), "notes": ("local", ""),
                      "extra": ("local", "")}
