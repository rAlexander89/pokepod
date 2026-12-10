"""Other kinds of app, builds, seeds and Node versions, end to end on a fake monorepo with a fake probe: the Apps page shows
what each app takes, describe_app teaches QA, doctor reports a note without failing, and the run's alternatives are the
repo's other commands whose prerequisites are met."""
import json

import pytest
from fastapi.testclient import TestClient

from pokepod import bootstrap
from pokepod.entrypoints.cli import main
from pokepod.entrypoints.web.app import create_app
from tests import browser_app
from tests.builders import make_container, payload, set_stage, sync, ticket

STATE = {"tools": {"python3"}, "built": False, "imports": True, "node": "v18.19.0",
         "plan": {"manager": "fnm", "version": "20", "installed": False, "install": "fnm install 20", "script": ""}}


class FakeProbe:
    def __init__(self, repo="", root=""):
        self.repo, self.root = repo, root

    def profile(self):
        return ""

    def aws_session(self, profile):
        return "live"

    def docker_running(self):
        return True

    def containers_up(self):
        return set()

    def env_names(self):
        return set()

    def node_version(self):
        return STATE["node"]

    def node_plan(self, spec, source=""):
        return STATE["plan"]

    def deps_installed(self):
        return True

    def tool_present(self, name):
        return name in STATE["tools"]

    def outputs_exist(self, paths, any_of=False):
        return STATE["built"]

    def python_imports(self, interpreter, module, folder=""):
        return STATE["imports"]

    def bundle_ready(self, folder=""):
        return True


def write(repo, files):
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text if isinstance(text, str) else json.dumps(text))


@pytest.fixture
def world(tmp_path, monkeypatch):
    STATE.update(tools={"python3"}, built=False, imports=True, node="v18.19.0",
                 plan={"manager": "fnm", "version": "20", "installed": False, "install": "fnm install 20", "script": ""})
    monkeypatch.setattr(bootstrap.env_prereqs, "Probe", FakeProbe)
    repo = browser_app.make(tmp_path / "repo")
    write(repo, {
        "package.json": {"name": "rcc", "workspaces": ["apps/*", "packages/*"]},
        "pnpm-lock.yaml": "",
        ".nvmrc": "20\n",
        "apps/web/package.json": {"name": "@co/web", "dependencies": {"@co/ui": "workspace:*"},
                                  "scripts": {"dev": "vite", "db:seed": "tsx seed.ts"}},
        "packages/ui/package.json": {"name": "@co/ui", "main": "./dist/index.js", "scripts": {"build": "tsup"}},
        "apps/api/pyproject.toml": '[project]\ndependencies = ["fastapi", "uvicorn"]\n',
        "apps/api/main.py": "from fastapi import FastAPI\napp = FastAPI()\n",
        "apps/api/alembic.ini": "",
    })
    container = make_container(tmp_path, repo=repo, forge="", usage_prediction=False)
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1")]))
        set_stage(s.conn, "ABC-1", "ready_for_qa")
    monkeypatch.setenv("POKEPOD_CONFIG", str(container.config_path))
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins), base_url="http://127.0.0.1")
    return container, client, repo


def test_the_apps_page_finds_the_python_api_and_the_web_app_and_says_what_each_takes(world):
    _, client, _ = world
    page = client.get("/settings/apps").text
    assert "python3 -m uvicorn main:app" in page and "cd apps/api" in page  # the API is found, run from its folder
    assert "Pokepod builds it" in page and "pnpm --filter @co/ui run build" in page  # the web app's package is built first
    assert "Seed data may need to run" in page and "pnpm --filter @co/web run db:seed" in page
    assert "Migrations may need to run" in page and "alembic upgrade head" in page
    assert "Install it with" in page and "fnm install 20" in page  # Node 20 asked for, fnm has none: the exact command
    assert "does not run it for you" in page


def test_a_node_that_a_manager_has_is_met_and_a_missing_tool_is_not(world):
    container, _, _ = world
    STATE["plan"] = {"manager": "fnm", "version": "20", "installed": True, "install": "", "script": ""}
    STATE["tools"] = set()
    container._checks_seen.clear()
    rows = {r["label"]: r for c in container.app_choices()["candidates"] for r in c["checks"]}
    assert any("runs the app under it with fnm" in label for label in rows)
    assert rows["`python3` is installed"]["state"] == "missing" and "python.org" in rows["`python3` is installed"]["fix"]


def test_describe_app_gives_qa_the_builds_the_seeds_and_the_migrations(world):
    container, _, _ = world
    facts = container.app_run_facts()
    web = facts["apps/web"]
    kinds = {(p["kind"], p.get("command", "")) for p in web["prereqs"]}
    assert ("build", "pnpm --filter @co/ui run build") in kinds and ("seed", "pnpm --filter @co/web run db:seed") in kinds
    assert ("migrate", "cd apps/api && alembic upgrade head") in {(p["kind"], p.get("command", "")) for p in facts["apps/api"]["prereqs"]}


def test_doctor_prints_a_build_or_a_seed_as_a_note_and_does_not_count_it_as_a_failure(world, capsys):
    container, _, _ = world
    container.upsert_app({"name": "web", "root": "apps/web", "command": "pnpm --filter @co/web run dev --port {port} --host 127.0.0.1"})
    STATE.update(node="v20.1.0")
    container._checks_seen.clear()
    main(["--config", str(container.config_path), "doctor"])
    out = capsys.readouterr().out
    assert "note   app web: Not built yet" in out and "note   app web: Seed data may need to run" in out
    assert not any(line.startswith("FAILED app web") for line in out.splitlines())


def test_the_runs_other_commands_are_the_repos_other_candidates_with_their_prerequisites_met(world):
    container, _, repo = world
    STATE["plan"] = {"manager": "fnm", "version": "20", "installed": True, "install": "", "script": ""}  # Node 20 is there
    write(repo, {"apps/web/package.json": {"name": "@co/web", "scripts": {"dev": "vite", "start": "astro dev",
                                                                          "serve": "sst bind astro dev --stage dev"}}})
    saved = "pnpm --filter @co/web run dev --port {port} --host 127.0.0.1"
    others = container.app_alternatives(repo, "apps/web", saved)
    assert saved not in others and "pnpm --filter @co/web run start --port {port} --host 127.0.0.1" in others
    assert not any("sst bind" in c for c in others)  # needs an AWS profile that is not chosen: not started, said elsewhere


def test_the_builds_for_an_app_come_from_its_candidate_and_a_command_typed_by_hand_uses_the_folders(world):
    container, _, _ = world
    assert [b["command"] for b in container.builds_for("apps/web", "pnpm --filter @co/web run dev --port {port} --host 127.0.0.1")] == [
        "pnpm --filter @co/ui run build"]
    assert [b["command"] for b in container.builds_for("apps/web", "my-own-start")] == ["pnpm --filter @co/ui run build"]
    assert container.builds_for("", "nothing") == []


# --- a build that fails is a flag about the build ---------------------------------------------------------------------

def test_a_build_the_app_needs_that_fails_is_a_stuck_flag_about_the_build_and_the_app_never_starts(world, monkeypatch):
    from pokepod.entrypoints import gateway as gateway_server
    from tests.entrypoints.test_browser_web import call
    container, _, repo = world
    STATE["node"] = "v20.1.0"  # the Node the repo asks for is there: the build is what is wrong
    web = "pnpm --filter @co/web run dev --port {port} --host 127.0.0.1"
    container.upsert_app({"name": "web", "root": "apps/web", "command": web})
    ran = []

    import subprocess
    import types

    def failing(argv, **kw):
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", "error TS2307: Cannot find module 'zod'\n")

    # this machine's own version managers must not wrap the build (the repo asks for Node 20 and the machine may have another)
    monkeypatch.setattr("pokepod.adapters.env.app_start.under_wanted_node", lambda command, cwd, root="": command)
    # only the build runner sees the fake: whatever other tests did to the global `subprocess.run` cannot reach it
    monkeypatch.setattr("pokepod.adapters.env.app_build.subprocess", types.SimpleNamespace(
        run=failing, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr("pokepod.adapters.runner.toolbox.deps.ensure", lambda *a, **k: None)
    s = container.settings()
    state = {"apps": list(s.apps), "unset": [], "candidates": list(s.app_candidates), "answers": {}, "notes": {}, "run": s.app_run()}
    g = gateway_server.Gateway(gateway_server.Scope({
        "POKEPOD_ROLE": "qa", "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(container.db_path), "POKEPOD_WORKTREE": str(repo),
        "POKEPOD_APP_CMD": web, "POKEPOD_APPS": json.dumps(state)}))
    g._toolbox.changed_files = lambda: ["apps/web/src/index.ts"]
    error, text = call(g, "start_app")
    assert error and "needs-human" in text, text
    assert ran, text
    assert ran and ran[0][:4] == ["pnpm", "--filter", "@co/ui", "run"]
    with container.session() as s2:
        [flag] = s2.tickets.open_questions("ABC-1")
    assert "build" in flag["card"]["summary"].lower() or "build" in flag["card"]["ask"].lower()
    assert "pnpm --filter @co/ui run build" in flag["card"]["ask"]
