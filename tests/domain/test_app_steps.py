"""Builds an app needs before it starts, and seeds and migrations to know about. Commands come only from scripts that exist."""
import json

from pokepod.domain.workspace import app_candidates as ac
from tests.domain.test_app_kinds import RAILS, repo


def pkg(name, deps=(), **more):
    scripts = more.pop("scripts", {})
    return json.dumps({"name": name, "scripts": scripts, "dependencies": {d: "workspace:*" for d in deps}, **more})


MONOREPO = {
    "package.json": pkg("rcc", workspaces=["apps/*", "packages/*"]),
    "pnpm-lock.yaml": "",
    "apps/web/package.json": pkg("@co/web", ["@co/ui"], scripts={"dev": "vite"}),
    "packages/ui/package.json": pkg("@co/ui", ["@co/tokens"], main="./dist/index.js", scripts={"build": "tsup"}),
    "packages/tokens/package.json": pkg("@co/tokens", exports={".": {"import": "./build/index.mjs"}}, scripts={"build": "tsc"}),
}


def steps(files, kind=None, command="pnpm --filter @co/web run dev --port {port} --host 127.0.0.1"):
    found = ac.candidates(*repo(files))
    cand = next(c for c in found if c["command"] == command) if command else found[0]
    return [p for p in cand["prereqs"] if p["kind"] == (kind or p["kind"]) and p["kind"] in ("build", "seed", "migrate")]


# --- builds ---------------------------------------------------------------------------------------------------------

def test_a_package_the_app_imports_is_built_first_and_what_it_depends_on_before_that():
    builds = steps(MONOREPO, "build")
    assert [b["command"] for b in builds] == ["pnpm --filter @co/tokens run build", "pnpm --filter @co/ui run build"]
    assert builds[0]["outputs"] == ["packages/tokens/build"] and builds[1]["outputs"] == ["packages/ui/dist"]
    assert all(b["auto"] for b in builds)  # Pokepod runs these: their scripts and their folders are known


def test_a_package_whose_entry_is_a_source_file_is_not_a_build():
    files = {**MONOREPO, "packages/ui/package.json": pkg("@co/ui", main="./src/index.ts", scripts={"build": "tsup"}),
             "packages/tokens/package.json": pkg("@co/tokens", main="./src/index.ts", scripts={"build": "tsc"})}
    assert steps(files, "build") == []


def test_a_package_with_no_build_script_is_never_given_a_command():
    files = {**MONOREPO, "packages/ui/package.json": pkg("@co/ui", ["@co/tokens"], main="./dist/index.js")}
    assert [b["command"] for b in steps(files, "build")] == ["pnpm --filter @co/tokens run build"]


def test_a_build_the_docs_say_comes_first_is_a_step_only_when_the_app_has_that_script():
    files = {"package.json": pkg("site", scripts={"dev": "vite", "build": "vite build"}),
             "README.md": "Run `npm run build` first, then `npm run dev`.\n"}
    build = steps(files, "build", command="npm run dev -- --port {port} --host 127.0.0.1")
    assert [b["command"] for b in build] == ["npm run build"] and build[0]["any"]
    assert "dist" in build[0]["outputs"] and "first" in build[0]["why"]
    nothing = {"package.json": pkg("site", scripts={"dev": "vite"}), "README.md": "Run `npm run build` first.\n"}
    assert steps(nothing, "build", command="npm run dev -- --port {port} --host 127.0.0.1") == []


# --- seed and migrate -----------------------------------------------------------------------------------------------

def test_seed_and_migrate_scripts_are_found_and_never_the_ones_that_destroy_or_deploy():
    files = {"package.json": pkg("api", scripts={"dev": "vite", "db:seed": "x", "db:migrate": "x", "db:reset": "x",
                                                "migrate:prod": "x", "db:drop": "x", "seed:clean": "x", "prisma:migrate": "x"})}
    found = steps(files, command="npm run dev -- --port {port} --host 127.0.0.1")
    assert sorted((s["kind"], s["command"]) for s in found) == sorted([
        ("migrate", "npm run db:migrate"), ("migrate", "npm run prisma:migrate"), ("seed", "npm run db:seed")])


def test_a_workspace_apps_seed_script_is_run_through_its_package():
    files = {**MONOREPO, "apps/web/package.json": pkg("@co/web", scripts={"dev": "vite", "db:seed": "tsx seed.ts"})}
    seeds = steps(files, "seed")
    assert [s["command"] for s in seeds] == ["pnpm --filter @co/web run db:seed"]


def test_a_seed_the_docs_name_without_a_script_is_only_a_sentence_with_no_command():
    files = {"package.json": pkg("site", scripts={"dev": "vite"}), "README.md": "Seed the database before you start the app.\n"}
    seeds = steps(files, "seed", command="npm run dev -- --port {port} --host 127.0.0.1")
    assert len(seeds) == 1 and seeds[0]["command"] == "" and "Seed the database" in seeds[0]["why"]


def test_a_seed_script_named_only_in_the_docs_and_not_in_package_json_is_not_a_command():
    files = {"package.json": pkg("site", scripts={"dev": "vite"}), "README.md": "Run `npm run load-data` to seed the database.\n"}
    seeds = steps(files, "seed", command="npm run dev -- --port {port} --host 127.0.0.1")
    assert [s["command"] for s in seeds] == [""]


def test_rails_django_alembic_and_make_targets():
    rails = {**RAILS, "db/migrate/001_x.rb": "", "db/seeds.rb": ""}
    found = [(s["kind"], s["command"]) for s in steps(rails, command="PORT={port} bin/dev")]
    assert ("migrate", "bin/rails db:migrate") in found and ("seed", "bin/rails db:seed") in found
    django = ac.candidates(*repo({"manage.py": "", "requirements.txt": "django"}))[0]["prereqs"]
    assert any(p["kind"] == "migrate" and p["command"] == "python3 manage.py migrate" for p in django)
    alembic = ac.candidates(*repo({"requirements.txt": "fastapi", "main.py": "app = FastAPI()", "alembic.ini": ""}))[0]["prereqs"]
    assert any(p["kind"] == "migrate" and p["command"] == "alembic upgrade head" for p in alembic)
    made = ac.candidates(*repo({"Makefile": "dev:\n\techo run\nseed:\n\techo seed\nmigrate:\n\techo go\n"}))[0]["prereqs"]
    assert {(p["kind"], p["command"]) for p in made if p["kind"] != "deps"} >= {("seed", "make seed"), ("migrate", "make migrate")}


def test_no_more_than_three_of_a_kind_and_none_twice():
    scripts = {"dev": "vite", **{f"db:seed:{n}": "x" for n in "abcde"}, "db:seed": "x"}
    seeds = steps({"package.json": pkg("s", scripts=scripts)}, "seed", command="npm run dev -- --port {port} --host 127.0.0.1")
    assert len(seeds) <= 3 and len({s["command"] for s in seeds}) == len(seeds)
