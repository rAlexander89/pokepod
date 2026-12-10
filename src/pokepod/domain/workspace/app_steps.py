"""What has to happen before an app starts: a build, a database seed, a migration. Pure.

Three kinds of step, found from the repo and never guessed:

- **build**: a workspace package the app imports whose entry points into `dist`, `build` or `out`, and has a `build` script,
  is not usable until it is built (`Cannot find module '/repo/packages/ui/dist/index.js'`). Each is a step with the folder
  it makes, so a start can tell whether it is already there. A build the docs say comes first (`pnpm run build`) and that is
  the app's own script is a step too. These are run before the app starts, in the same fixed shape as the start command.
- **seed** and **migrate**: scripts named for them (`db:seed`, `db:migrate`, `prisma:migrate`, `make seed`, Rails'
  `db:seed`, Django's `migrate`, Alembic) and the sentences in the docs that say to. They change a database, so Pokepod
  does not run them: they are reported, with the command, for the person and the scout to act on.

`for_candidate` returns prerequisites in the shape app_prereqs reads: {kind, command, outputs, auto, why, source}. A command
is built only from a script name that exists in a package.json (or a Makefile target), by the same shape as the start
command; a name from the docs that matches nothing is only a sentence.
"""

from __future__ import annotations

import json
import re
from typing import Callable

BUILD_DIRS = ("dist", "build", "out")
_ANY_OUT = ("dist", "build", ".next", ".output", "out")
_SEED = re.compile(r"^(?:db[:_-]|prisma[:_-]|typeorm[:_-]|knex[:_-])?seed(?:[:_-](?:dev|local|data|db|all))?$", re.I)
_MIGRATE = re.compile(r"^(?:(?:db|prisma|typeorm|knex|drizzle)[:_-])?(?:migrate|migrations?)(?:[:_-](?:dev|local|up|latest|run))?$"
                      r"|^(?:db|prisma|drizzle)[:_-]push$|^(?:db[:_-])?setup$", re.I)
_NEVER = re.compile(r"rollback|down|reset|drop|clean|prod|production|undo|revert|destroy|wipe|deploy", re.I)
_SAFE_NAME = re.compile(r"[\w@./:-]+")
_SAFE_SCRIPT = re.compile(r"[\w:.-]+")
MAX_PER_KIND = 3


def run_script(manager: str, script: str, package: str = "") -> str:
    """`pnpm --filter pkg run build`: a script of a package, in the shape the start command uses."""
    if not package:
        return f"{manager} run {script}"
    if manager == "pnpm":
        return f"pnpm --filter {package} run {script}"
    if manager == "yarn":
        return f"yarn workspace {package} run {script}"
    if manager == "bun":
        return f"bun run --filter {package} {script}"
    return f"npm run {script} --workspace {package}"


def workspace_packages(roots: list[str], read: Callable[[str], str]) -> dict[str, dict]:
    """{folder: {name, deps, scripts, outputs}} for the workspace packages. `outputs` are the build folders (`dist`) the
    package's entry points (`main`, `module`, `types`, `exports`) lead into."""
    found: dict[str, dict] = {}
    for rel in roots:
        try:
            data = json.loads(read(f"{rel}/package.json"))
        except (ValueError, TypeError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("name"), str) or not _SAFE_NAME.fullmatch(data["name"]):
            continue
        deps = sorted({d for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")
                       if isinstance(data.get(key), dict) for d in data[key]})
        scripts = data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
        found[rel] = {"name": data["name"], "deps": deps, "scripts": sorted(k for k in scripts if isinstance(k, str)),
                      "outputs": _outputs(data)}
    return found


def _outputs(data: dict) -> list[str]:
    paths: list[str] = []

    def walk(value, depth=0):
        if isinstance(value, str):
            paths.append(value)
        elif isinstance(value, dict) and depth < 5:
            for v in value.values():
                walk(v, depth + 1)
        elif isinstance(value, list) and depth < 5:
            for v in value:
                walk(v, depth + 1)

    for key in ("main", "module", "types", "typings", "exports", "browser"):
        if key in data:
            walk(data[key])
    out = []
    for p in paths:
        first = p.removeprefix("./").split("/", 1)[0] if "/" in p.removeprefix("./") else ""
        if first in BUILD_DIRS and first not in out:
            out.append(first)
    return out


def _needed_packages(app_root: str, pkgs: dict[str, dict]) -> list[str]:
    """The folders of the workspace packages the app at `app_root` depends on, directly or through others, each after the
    packages it needs, so they can be built in that order."""
    by_name = {p["name"]: folder for folder, p in pkgs.items()}
    order: list[str] = []
    seen: set[str] = set()

    def visit(folder: str) -> None:
        for dep in pkgs.get(folder, {}).get("deps", []):
            target = by_name.get(dep)
            if target and target not in seen and target != app_root:
                seen.add(target)
                visit(target)
                order.append(target)

    visit(app_root)
    return order


def for_candidate(c: dict, facts: dict, *, read: Callable[[str], str], listdir: Callable[[str], list[str]],
                  pkgs: dict[str, dict], manager: str, folder: str, names=()) -> list[dict]:
    """The build, seed and migrate steps of one candidate, as prerequisites. `folder` is the app's folder ("" for the root),
    `names` the names at the repo's root."""
    out: list[dict] = []
    source = c["source"]
    if source.endswith("package.json"):
        out += _node(c, facts, read, pkgs, manager, folder)
    out += _framework(c, folder, listdir, set(names))
    out += _makefile(read, folder)
    out += _doc_sentences(facts, out)
    return _cap(out)


def _scripts(read, path: str) -> dict:
    try:
        data = json.loads(read(path))
        scripts = data.get("scripts") if isinstance(data, dict) else {}
        return scripts if isinstance(scripts, dict) else {}
    except (ValueError, TypeError):
        return {}


def _node(c: dict, facts: dict, read, pkgs, manager: str, folder: str) -> list[dict]:
    out: list[dict] = []
    me = pkgs.get(folder, {})
    # a package the app imports, built into a folder that does not exist until it is built
    for dep in _needed_packages(folder, pkgs):
        p = pkgs[dep]
        if "build" in p["scripts"] and p["outputs"]:
            out.append({"kind": "build", "command": run_script(manager, "build", p["name"]), "auto": True,
                        "outputs": [f"{dep}/{o}" for o in p["outputs"]], "source": f"{dep}/package.json",
                        "why": f"{p['name']} is imported from its built `{p['outputs'][0]}` folder, which is made by its build"})
    own = _scripts(read, f"{folder}/package.json" if folder else "package.json")
    root_scripts = _scripts(read, "package.json") if folder else own
    package = me.get("name", "") if folder else ""
    for step in facts.get("steps", []):
        script = step["script"] if _SAFE_SCRIPT.fullmatch(step.get("script") or "") else ""
        if step["kind"] == "build" and script == "build" and "build" in own and not any(o["kind"] == "build" and o["source"]
                                                                                     == f"{folder}/package.json" for o in out):
            out.append({"kind": "build", "command": run_script(manager, "build", package), "auto": True,
                        "outputs": [f"{folder}/{d}" if folder else d for d in _ANY_OUT], "any": True, "source": step["source"],
                        "why": step["sentence"]})
        elif step["kind"] == "build" and script in root_scripts and folder and script not in own:
            out.append({"kind": "build", "command": run_script(manager, script), "auto": False, "outputs": [],
                        "source": step["source"], "why": step["sentence"]})
        elif step["kind"] in ("seed", "migrate") and script and (script in own or script in root_scripts):
            at = package if script in own and folder else ""
            out.append({"kind": step["kind"], "command": run_script(manager, script, at), "source": step["source"],
                        "why": step["sentence"]})
    for scripts, package_name in ((own, package), (root_scripts, "")):
        for name in scripts:
            if not isinstance(name, str) or _NEVER.search(name):
                continue
            kind = "seed" if _SEED.fullmatch(name) else "migrate" if _MIGRATE.fullmatch(name) else ""
            if kind and _SAFE_SCRIPT.fullmatch(name):
                out.append({"kind": kind, "command": run_script(manager, name, package_name),
                            "source": f"{folder}/package.json" if scripts is own and folder else "package.json",
                            "why": f"the repo has a `{name}` script that {'seeds' if kind == 'seed' else 'migrates'} the database"})
    return out


def _framework(c: dict, folder: str, listdir, names: set) -> list[dict]:
    """Rails, Django and Alembic say where their migrations and seeds are."""
    inside = set(listdir(folder)) if folder else names
    lead = f"cd {folder} && " if folder and re.fullmatch(r"[\w./-]+", folder) else ""
    out: list[dict] = []
    script = c.get("script", "")
    if c.get("name") in ("bin/dev", "rails"):
        db = set(listdir(f"{folder}/db" if folder else "db"))
        if "migrate" in db:
            out.append({"kind": "migrate", "command": f"{lead}bin/rails db:migrate", "source": f"{folder}/db/migrate".lstrip("/"),
                        "why": "the Rails app has migrations to run before it can use its database"})
        if "seeds.rb" in db:
            out.append({"kind": "seed", "command": f"{lead}bin/rails db:seed", "source": f"{folder}/db/seeds.rb".lstrip("/"),
                        "why": "the Rails app has seed data (`db/seeds.rb`)"})
    if "manage.py" in c.get("command", ""):
        prefix = re.sub(r"^cd \S+ && ", "", c["command"].split("manage.py")[0])
        out.append({"kind": "migrate", "command": f"{lead}{prefix}manage.py migrate", "source": "manage.py",
                    "why": "a Django app needs its migrations applied"})
    if c.get("name") in ("uvicorn", "flask", "gunicorn") and "alembic.ini" in inside:
        runner = re.match(r"^(?:cd \S+ && )?((?:uv|poetry|pipenv) run )?", script).group(1) or ""
        out.append({"kind": "migrate", "command": f"{lead}{runner}alembic upgrade head", "source": f"{folder}/alembic.ini".lstrip("/"),
                    "why": "the app has Alembic migrations (`alembic.ini`)"})
    return out


def _makefile(read, folder: str) -> list[dict]:
    text = ""
    for name in ("Makefile", "makefile", "GNUmakefile"):
        text = read(f"{folder}/{name}" if folder else name)
        if text:
            break
    out = []
    for target, kind in (("seed", "seed"), ("db-seed", "seed"), ("db_seed", "seed"), ("migrate", "migrate"),
                         ("db-migrate", "migrate"), ("db_migrate", "migrate")):
        if re.search(rf"^{re.escape(target)}\s*:(?!=)", text, re.M):
            lead = f"cd {folder} && " if folder and re.fullmatch(r"[\w./-]+", folder) else ""
            out.append({"kind": kind, "command": f"{lead}make {target}", "source": f"{folder}/Makefile".lstrip("/"),
                        "why": f"the Makefile has a `{target}` target"})
    return out


def _doc_sentences(facts: dict, found: list[dict]) -> list[dict]:
    """A seed or migration the docs name that no script or target was found for: only the sentence, no command."""
    have = {s["kind"] for s in found if s["kind"] in ("seed", "migrate")}
    out = []
    for step in facts.get("steps", []):
        if step["kind"] in ("seed", "migrate") and step["kind"] not in have and not any(
                o["kind"] == step["kind"] for o in out):
            out.append({"kind": step["kind"], "command": "", "source": step["source"], "why": step["sentence"]})
    return out


def _cap(steps: list[dict]) -> list[dict]:
    counts: dict[str, int] = {}
    seen: set = set()
    out = []
    for s in steps:
        key = (s["kind"], s.get("command") or s["why"])
        if key in seen or counts.get(s["kind"], 0) >= MAX_PER_KIND:
            continue
        seen.add(key)
        counts[s["kind"]] = counts.get(s["kind"], 0) + 1
        out.append(s)
    order = {"build": 0, "migrate": 1, "seed": 2}
    return sorted(out, key=lambda s: order[s["kind"]])
