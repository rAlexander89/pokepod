"""Apps that are not a Node package: a Python web app, a Rails app, a Go program, a Procfile. Pure.

The same rule as for Node holds: a repo file may only SELECT among commands built here from a fixed shape. A Python app is
found by the framework its dependency files name and by the module that makes the app object (`app = FastAPI()` in
`app/main.py` gives `python3 -m uvicorn app.main:app --host 127.0.0.1 --port {port}`); a Rails app by its Gemfile and its
`bin/dev` or `bin/rails`; a Go program by `go.mod` and its `main` packages; a Procfile by the NAME of a web-like process,
which becomes `foreman start web -p {port}` (the process's own line is run by foreman, as a package script is run by pnpm,
and is never read or run by Pokepod). A name, a module and a path are taken only when they are plain words.

Each item is {command, source, script, name, server, prereqs}. `source` is the manifest the app was found by, so the folder
of the app can be told from it (`apps/api/pyproject.toml` is the app in `apps/api`).
"""

from __future__ import annotations

import re
from typing import Callable

MANIFESTS = ("package.json", "pyproject.toml", "requirements.txt", "Pipfile", "Gemfile", "go.mod", "Procfile", "Procfile.dev",
             "manage.py")
_GROUPS = ("apps", "services", "packages")
_SINGLE = ("backend", "server", "api", "web", "service")
_SAFE = re.compile(r"[\w.-]+")
_PATH = re.compile(r"[\w./-]+")
MAX_FOLDERS = 40

_ENTRIES = ("main.py", "app.py", "server.py", "api.py", "wsgi.py", "asgi.py", "app/main.py", "app/app.py", "src/main.py",
            "src/app.py", "src/app/main.py", "api/main.py", "backend/main.py", "server/main.py", "app/__init__.py")
_APP = re.compile(r"^(\w+)\s*(?::\s*[\w.\[\], ]+)?=\s*(FastAPI|Starlette|Quart|Litestar|Flask)\s*\(", re.M)
_FACTORY = re.compile(r"^def\s+(create_app|make_app)\s*\(", re.M)
_WSGI = re.compile(r"^(application|app)\s*=", re.M)
_WEB_NAMES = ("web", "server", "api", "app", "dev")
_GO_SERVER_NAMES = ("server", "api", "web", "app", "service", "http", "serve", "backend")
_GO_SERVES = re.compile(r"ListenAndServe|http\.Server\b|gin\.(?:Default|New)\(|echo\.New\(|fiber\.New\(|chi\.NewRouter\(")
_RAILS = re.compile(r"""^\s*gem\s+['"]rails['"]""", re.M)
_PROC = re.compile(r"^([A-Za-z][\w-]*)\s*:\s*\S", re.M)
_SKIP_DIRS = {"tests", "test", "docs", "venv", ".venv", "node_modules", "migrations", "scripts", "static", "templates"}


def detect(names, read: Callable[[str], str], listdir: Callable[[str], list[str]]) -> list[dict]:
    """The non-Node apps of a repo, one folder at a time: the repo root, then `apps/*`, `services/*`, `packages/*` and a few
    usual single folders (`backend`, `api`...)."""
    have = set(names)
    out: list[dict] = []
    for rel in _folders(have, listdir):
        inside = have if not rel else set(listdir(rel))
        out += _python(rel, inside, read, listdir)
        out += _rails(rel, inside, read, listdir)
        out += _go(rel, inside, read, listdir)
        out += _procfile(rel, inside, read)
    return out


def folder_of(source: str) -> str:
    """The folder a manifest is in ("" for the repo root)."""
    head, sep, tail = source.rpartition("/")
    return head if sep and tail in MANIFESTS else ""


def _folders(have: set, listdir: Callable[[str], list[str]]) -> list[str]:
    found = [""]
    for group in _GROUPS:
        if group in have:
            found += [f"{group}/{n}" for n in sorted(listdir(group)) if _SAFE.fullmatch(n) and not n.startswith(".")]
    found += [d for d in _SINGLE if d in have]
    return list(dict.fromkeys(found))[:MAX_FOLDERS]


def _at(rel: str, name: str) -> str:
    return f"{rel}/{name}" if rel else name


def _in(rel: str, command: str) -> str:
    """A command that runs in a folder of the repo: `cd apps/api && ...`, the folder being a plain path."""
    return f"cd {rel} && {command}" if rel and _PATH.fullmatch(rel) else command


def _tool(name: str, why: str) -> dict:
    return {"kind": "tool", "name": name, "why": why}


# --- Python -----------------------------------------------------------------------------------------------------------

def _python(rel: str, inside: set, read, listdir) -> list[dict]:
    marker = next((m for m in ("pyproject.toml", "requirements.txt", "Pipfile") if m in inside), "")
    if not marker and "manage.py" not in inside:
        return []
    runner = _runner(inside)
    interpreter = _interpreter(inside)
    py = f"{runner} python" if runner else interpreter
    if "manage.py" in inside:  # Django: the repo root's is found with the other candidates; one in a folder is found here
        if rel:
            return [_python_item(rel, marker or "manage.py", f"{py} manage.py runserver 127.0.0.1:{{port}}", "manage.py",
                                 runner, interpreter, "django")]
        return []
    deps = " ".join(read(_at(rel, m)).lower()[:60_000] for m in ("pyproject.toml", "requirements.txt", "Pipfile") if m in inside)
    out: list[dict] = []
    for path, obj, kind in _entry(rel, inside, read, listdir):
        module = path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
        if path.startswith("src/") and path.count("/") >= 2:  # src/<package>/...: the package is importable by its own name
            module = module.removeprefix("src.")
        if not all(_SAFE.fullmatch(p) for p in module.split(".")) or not _SAFE.fullmatch(obj):
            continue
        if kind == "asgi":
            out.append(_python_item(rel, marker, f"{py} -m uvicorn {module}:{obj} --host 127.0.0.1 --port {{port}}", "uvicorn",
                                    runner, interpreter, "uvicorn"))
        elif kind == "asgi_factory":
            out.append(_python_item(rel, marker, f"{py} -m uvicorn --factory {module}:{obj} --host 127.0.0.1 --port {{port}}",
                                    "uvicorn", runner, interpreter, "uvicorn"))
        elif kind == "flask":
            out.append(_python_item(rel, marker, f"{py} -m flask --app {module}:{obj} run --host 127.0.0.1 --port {{port}}",
                                    "flask", runner, interpreter, "flask"))
        if "gunicorn" in deps and kind in ("flask", "wsgi"):
            out.append(_python_item(rel, marker, f"{py} -m gunicorn {module}:{obj} --bind 127.0.0.1:{{port}}", "gunicorn",
                                    runner, interpreter, "gunicorn"))
    return out[:4]


def _python_item(rel: str, marker: str, command: str, name: str, runner: str, interpreter: str, module: str) -> dict:
    tool = runner.split()[0] if runner else ("python3" if interpreter == "python3" else "")
    prereqs = ([_tool(tool, "this is a Python app")] if tool else []) + [
        {"kind": "deps", "stack": "python", "module": module, "interpreter": "" if runner else interpreter, "folder": rel,
         "manifest": marker.rpartition("/")[2], "why": "a Python app needs its packages installed"}]
    return {"command": _in(rel, command), "source": _at(rel, marker), "script": command, "name": name, "server": True,
            "prereqs": prereqs}


def _runner(inside: set) -> str:
    """`uv run`, `poetry run` or `pipenv run` when the project is managed by it (its lock file is in the app's folder)."""
    for lock, runner in (("uv.lock", "uv run"), ("poetry.lock", "poetry run"), ("Pipfile.lock", "pipenv run")):
        if lock in inside:
            return runner
    return ""


def _interpreter(inside: set) -> str:
    return next((f"{env}/bin/python" for env in (".venv", "venv") if env in inside), "python3")


def _entry(rel: str, inside: set, read, listdir=lambda folder: []) -> list[tuple[str, str, str]]:
    """[(file, object, kind)] for the files that make the web app object: kind is asgi, asgi_factory, flask or wsgi."""
    paths = list(_ENTRIES)
    for name in sorted(inside):
        if name not in _SKIP_DIRS and not name.startswith(".") and _SAFE.fullmatch(name) and "." not in name and len(paths) < 30:
            paths += [f"{name}/main.py", f"{name}/app.py"]
    if "src" in inside:  # src layout: src/<package>/app.py, src/<package>/web/app.py, src/<package>/entrypoints/web/app.py ...
        for package in sorted(listdir(_at(rel, "src")))[:6]:
            if _SAFE.fullmatch(package) and "." not in package:
                paths += [f"src/{package}/{where}{name}.py" for where in ("", "web/", "api/", "server/", "entrypoints/web/", "entrypoints/api/")
                          for name in ("app", "main")]
    seen: set = set()
    out: list[tuple[str, str, str]] = []
    for p in dict.fromkeys(paths):
        if "/" in p and p.split("/")[0] not in inside:
            continue
        text = read(_at(rel, p))[:100_000]
        if not text:
            continue
        before = len(out)
        for obj, framework in _APP.findall(text):
            if (p, obj) not in seen:
                seen.add((p, obj))
                out.append((p, obj, "flask" if framework == "Flask" else "asgi"))
        factory = _FACTORY.search(text)
        if len(out) == before and factory and re.search(r"\bFlask\b", text):
            out.append((p, factory.group(1), "flask"))
        elif len(out) == before and factory and re.search(r"\b(FastAPI|Starlette|Litestar|Quart)\s*\(", text):
            out.append((p, factory.group(1), "asgi_factory"))
        elif len(out) == before and p.endswith("wsgi.py") and _WSGI.search(text):
            out.append((p, _WSGI.search(text).group(1), "wsgi"))
    return out


# --- Rails ------------------------------------------------------------------------------------------------------------

def _rails(rel: str, inside: set, read, listdir) -> list[dict]:
    if "Gemfile" not in inside or not _RAILS.search(read(_at(rel, "Gemfile"))[:100_000]):
        return []
    binary = set(listdir(_at(rel, "bin")))
    base = {"source": _at(rel, "Gemfile"), "server": True,
            "prereqs": [_tool("bundle", "this is a Ruby on Rails app"),
                        {"kind": "deps", "stack": "ruby", "why": "a Rails app needs its gems installed", "folder": rel}]}
    out = []
    if "dev" in binary:
        script = "PORT={port} bin/dev"
        out.append({**base, "command": _in(rel, script), "script": script, "name": "bin/dev"})
    command = "bin/rails server -b 127.0.0.1 -p {port}" if "rails" in binary else "bundle exec rails server -b 127.0.0.1 -p {port}"
    out.append({**base, "command": _in(rel, command), "script": command, "name": "rails"})
    return out


# --- Go ---------------------------------------------------------------------------------------------------------------

def _go(rel: str, inside: set, read, listdir) -> list[dict]:
    if "go.mod" not in inside:
        return []
    base = {"source": _at(rel, "go.mod"), "prereqs": [_tool("go", "this is a Go program")]}
    out = []
    if ".air.toml" in inside:
        script = "PORT={port} air"
        out.append({**base, "command": _in(rel, script), "script": script, "name": "air", "server": True,
                    "prereqs": [_tool("go", "this is a Go program"), _tool("air", "the repo reloads it with air")]})
    mains = []
    if "main.go" in inside:
        mains.append(("", read(_at(rel, "main.go"))[:50_000]))
    for n in sorted(listdir(_at(rel, "cmd")))[:8]:
        if _SAFE.fullmatch(n) and "main.go" in listdir(_at(rel, f"cmd/{n}")):
            mains.append((n, read(_at(rel, f"cmd/{n}/main.go"))[:50_000]))
    for n, text in mains:
        target = f"./cmd/{n}" if n else "."
        script = f"PORT={{port}} go run {target}"
        serves = n in _GO_SERVER_NAMES or bool(_GO_SERVES.search(text))
        out.append({**base, "command": _in(rel, script), "script": script, "name": "go", "server": serves})
    return out[:4]


# --- Procfile ---------------------------------------------------------------------------------------------------------

def _procfile(rel: str, inside: set, read) -> list[dict]:
    out = []
    python = any(m in inside for m in ("pyproject.toml", "requirements.txt", "Pipfile"))
    for file in ("Procfile", "Procfile.dev"):
        if file not in inside:
            continue
        names = [n for n in _PROC.findall(read(_at(rel, file))[:20_000]) if n in _WEB_NAMES]
        for process in sorted(dict.fromkeys(names), key=_WEB_NAMES.index)[:1]:  # its web process, `web` before the others
            tool = "honcho" if python else "foreman"
            where = f" -f {file}" if file != "Procfile" else ""
            where += f" -d {rel}" if rel and _PATH.fullmatch(rel) else ""
            command = f"{tool} start {process}{where} -p {{port}}"
            out.append({"command": command, "source": _at(rel, file), "script": command, "name": tool, "server": True,
                        "prereqs": [_tool(tool, f"the repo has a {file}, started with {tool}")]})
    return out
