"""The commands that might start a repo's app, ranked, each with why. Pure.

The repo's own instructions come first (`app_docs`): a script its README names as the way to run ranks first, one it says
does not work on its own ranks last, with the sentence quoted. Without instructions a plain local web server comes first. A
script that needs cloud credentials, asks for a stage name, or starts a whole stack of containers is a candidate with
prerequisites (a live login, Docker); it ranks below plain ones only when no document names it. Only commands built here from
a fixed shape are returned: nothing written in the repo becomes the command except the package's own name.
"""

from __future__ import annotations

import json
import re
import shlex
from typing import Callable

from pokepod.domain.workspace import app_docs, app_kinds, app_steps, node_version

SCRIPTS = ("dev", "start", "serve")
SERVERS = {"vite", "astro", "next", "nuxt", "nuxi", "ng", "remix", "webpack-dev-server", "react-scripts", "parcel",
           "svelte-kit", "http-server", "runserver", "uvicorn", "flask"}
_PORT_AND_HOST = {"vite", "astro", "nuxt", "nuxi", "ng"}  # these listen on "localhost" only unless told an address
_MANAGERS = (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lockb", "bun"), ("bun.lock", "bun"))
_COMPOSE = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")
_CONCERNS = (
    (re.compile(r"\bsst\s+(dev|bind|deploy)\b"), "`sst` needs AWS credentials and asks for a stage name, so it is not a plain local app"),
    (re.compile(r"\bcdk\b"), "`cdk` works on cloud infrastructure and needs credentials"),
    (re.compile(r"\bterraform\b|\bpulumi\b|\bserverless\s+deploy\b|\bsls\s+deploy\b"), "it works on cloud infrastructure and needs credentials"),
    (re.compile(r"docker[ -]compose\s+up\b"), "it starts a whole stack of containers, not one local web server"),
    (re.compile(r"\bAWS_PROFILE\b|\baws-vault\b|--profile\b|\bgcloud\b"), "it reads a cloud profile, so it needs credentials"),
)
_DEV_SCRIPT = re.compile(r"develop|(?:dev|start|serve)[:_-](?:dev|develop|development|local|server|web|app|watch)|"
                         r"(?:local|web)[:_-](?:dev|start|serve)")
_NOT_DEV = re.compile(r"build|test|e2e|lint|prod|storybook|docs|preview|debug|inspect|mobile|native|ios|android|worker|cli", re.I)
_COMPOSE_UP = re.compile(r"docker[ -]compose\s+up\b")
_WORKSPACE_DIRS = ("apps", "packages", "services")


def concerns(text: str) -> list[str]:
    """Why a command is not a plain local app, one reason for each thing it does."""
    return [why for pattern, why in _CONCERNS if pattern.search(text)]


def candidates(names, read: Callable[[str], str], listdir: Callable[[str], list[str]]) -> list[dict]:
    """[{command, source, script, concerns, note}] best first. `read` returns a file's text or "" (a path inside the repo);
    `listdir` returns the names in a folder of the repo, or []."""
    have = set(names)
    manager = next((m for lock, m in _MANAGERS if lock in have), "npm")
    found: list[dict] = []
    if "package.json" in have:
        found += _node("package.json", read("package.json"), manager, root=True)
    for rel in workspace_roots(have, read, listdir):
        found += _node(f"{rel}/package.json", read(f"{rel}/package.json"), manager, root=False, rel=rel)
    found += _makefile(have, read)
    if any(c in have for c in _COMPOSE):
        found.append(_item("docker compose up", "docker-compose", "docker compose up"))
    if "manage.py" in have:
        runner = "uv run " if "uv.lock" in have else "poetry run " if "poetry.lock" in have else ""
        found.append(_item(f"{runner}python3 manage.py runserver 127.0.0.1:{{port}}", "manage.py", "manage.py runserver"))
    for other in app_kinds.detect(names, read, listdir):  # a Python, Rails or Go app, or a Procfile
        found.append(_item(other["command"], other["source"], other["script"], other["name"], server=other["server"],
                           base=other["prereqs"]))
    seen: set[str] = set()
    unique = [c for c in found if not (c["command"] in seen or seen.add(c["command"]))]
    _read_the_docs(unique, read, listdir, have, manager)
    # stable: the repo's own order is kept. A script the docs name leads; one they say does not work on its own is last.
    return sorted(unique, key=lambda c: (bool(c["docs_broken"]), not c["docs"], bool(c["concerns"]) and not c["docs"],
                                         not c["server"]))


def pick(found: list[dict]) -> dict | None:
    """The candidate to start without asking: one the docs name, else the first plain one; never one the docs say fails."""
    ok = [c for c in found if not c["docs_broken"]]
    return next((c for c in ok if c["docs"]), None) or next((c for c in ok if not c["concerns"]), None)


def root_of(c: dict) -> str:
    """The folder of the app a candidate starts ("" for the repo root): where its package.json, pyproject.toml, Gemfile,
    go.mod or Procfile is."""
    return app_kinds.folder_of(c["source"])


def _read_the_docs(items: list[dict], read: Callable[[str], str], listdir: Callable[[str], list[str]], have: set = frozenset(),
                   manager: str = "npm") -> None:
    """Add what the documents say to each candidate: `docs` (named as the way to run: {source, sentence}), `docs_broken`
    (said not to work on its own), and `prereqs` (what running it takes). Only a name that matches a script that exists
    counts; the text is never a command."""
    cache: dict[str, dict] = {}
    pkgs = app_steps.workspace_packages(workspace_roots(set(have), read, listdir), read) if have else {}
    for c in items:
        root = root_of(c)
        if root not in cache:
            cache[root] = app_docs.scan(app_docs.gather(root, read, listdir))
            cache[root]["node"] = node_version.wanted(root, read)
        facts = cache[root]
        key = c["name"] if c["name"] in app_docs.SCRIPT_KEYS or c["name"] in app_docs.TOOL_KEYS else ""
        c["docs"] = facts["named"].get(key) if key else None
        c["docs_broken"] = facts["broken"].get(key) if key and c["docs"] is None else None
        c["prereqs"] = _prereqs(c, facts) + app_steps.for_candidate(c, facts, read=read, listdir=listdir, pkgs=pkgs,
                                                                    manager=manager, folder=root, names=have)


def _prereqs(c: dict, facts: dict) -> list[dict]:
    out: list[dict] = []
    text = c["script"]
    named = bool(c["docs"])
    if any(p.search(text) for p, _ in _CONCERNS[:1] + _CONCERNS[4:]) or (named and facts["aws"]):
        why = (facts["aws"] or {}).get("sentence", "") if named and facts["aws"] else ""
        out.append({"kind": "aws", "why": why or "this script binds cloud resources, so it needs a live cloud login",
                    "source": (facts["aws"] or {}).get("source", "") if why else ""})
    if _COMPOSE_UP.search(text) or re.search(r"\bLOCAL_DB\b|\bdocker\b", text) or (named and facts["docker"]):
        out.append({"kind": "docker", "containers": list(facts["containers"]) if named else [],
                    "why": (facts["docker"] or {}).get("sentence", "") if named and facts["docker"]
                    else "this script uses Docker or a local container",
                    "source": (facts["docker"] or {}).get("source", "") if named and facts["docker"] else ""})
    if c["source"].endswith("package.json"):  # a Node app: the version it wants, and that its packages are there
        if facts.get("node"):
            out.append({"kind": "node", "spec": facts["node"]["spec"], "source": facts["node"]["source"],
                        "why": f"the repo asks for Node {facts['node']['spec']}"})
        out.append({"kind": "deps", "why": "a Node app needs its packages installed"})
    out += c.get("base_prereqs", [])  # a Python, Rails or Go app: its tool and its packages
    if named:
        out += [{"kind": "env", "name": v} for v in facts["variables"]]
    return out


def _item(command: str, source: str, script: str, name: str = "", *, server: bool | None = None, base=()) -> dict:
    words = set(re.split(r"[\s&|;=]+", script))
    found = concerns(script)
    known = sorted(words & SERVERS)
    is_server = bool(known) if server is None else server
    label = known[0] if known else name or "server"
    note = (f"starts a local web server ({label})" if is_server else "a start script in the repo") if not found else found[0]
    return {"command": command, "source": source, "script": script, "concerns": found, "note": note, "server": is_server,
            "name": name, "docs": None, "docs_broken": None, "prereqs": [], "as_script": "", "base_prereqs": list(base)}


def _node(source: str, text: str, manager: str, *, root: bool, rel: str = "") -> list[dict]:
    try:
        data = json.loads(text)
        scripts = data["scripts"]
    except (ValueError, KeyError, TypeError):
        return []
    if not isinstance(scripts, dict):
        return []
    name = data.get("name") if isinstance(data.get("name"), str) else ""
    out = []
    for script in _script_names(scripts):
        body = scripts.get(script)
        if not isinstance(body, str) or not body.strip():
            continue
        package = "" if root else (name or f"./{rel}")
        item = _item(_node_command(manager, script, body, package), source, body, script)
        plain = _node_command(manager, script, body, package, bound=False)
        item["as_script"] = plain if plain != item["command"] else ""  # `run <script>`, to compare with a command saved before the quoted shape
        out.append(item)
    return out


_SAFE_WORD = re.compile(r"[\w@./=:+-]+")


def _bound_command(body: str, package: str) -> str:
    """A script that runs its server under `sst bind` takes the port inside the quoted command, because `sst bind astro dev
    --port 4412` hands --port to sst and the server quietly listens on its own port. Built only from the words of a script
    that is already in package.json, and only when each is a plain word: "" when the script is not that shape."""
    try:
        words = shlex.split(body)
    except ValueError:
        return ""
    if not words or not all(_SAFE_WORD.fullmatch(w) for w in words):
        return ""
    at = next((i for i, w in enumerate(words) if w == "sst" and i + 1 < len(words) and words[i + 1] == "bind"), -1)
    if at < 0:
        return ""
    before, rest = words[:at], words[at + 2:]
    options, inner = [], []
    i = 0
    while i < len(rest):
        w = rest[i]
        if w.startswith("--") and not inner:
            options.append(w)
            if i + 1 < len(rest) and not rest[i + 1].startswith("--") and rest[i + 1] not in SERVERS:
                options.append(rest[i + 1])
                i += 1
        elif not inner and w in SERVERS:
            inner.append(w)
        elif inner and not w.startswith("--"):
            inner.append(w)
        elif inner:  # an option after the server belongs to sst, as before
            options.append(w)
            if i + 1 < len(rest) and not rest[i + 1].startswith("--"):
                options.append(rest[i + 1])
                i += 1
        else:
            return ""
        i += 1
    if not inner:
        return ""
    server = set(inner)
    flags = "--port {port} --host 127.0.0.1" if server & _PORT_AND_HOST else "--port {port}" if "next" in server else ""
    if not flags:
        return ""
    run = f"pnpm --filter {package} exec" if package else "pnpm exec"
    return " ".join([run, *before, "sst", "bind", *options, f'"{" ".join([*inner, flags])}"'])


def _script_names(scripts: dict) -> list[str]:
    """`dev`, `start` and `serve` first, then the other names a repo gives a dev server (`develop`, `dev:local`, `start:dev`,
    `start:local`), in the order the package lists them. A name that builds, tests or serves a production build is not one."""
    extra = [n for n in scripts if isinstance(n, str) and n not in SCRIPTS and _DEV_SCRIPT.fullmatch(n)
             and not _NOT_DEV.search(n)]
    return list(SCRIPTS) + extra


def _node_command(manager: str, script: str, body: str, package: str, bound: bool = True) -> str:
    if bound and manager == "pnpm" and "sst" in body:
        bound = _bound_command(body, package)
        if bound:
            return bound
    words = set(re.split(r"[\s&|;=]+", body))
    flags = "--port {port} --host 127.0.0.1" if words & _PORT_AND_HOST else "--port {port}" if "next" in words else ""
    if not package:
        flags = ("-- " + flags) if flags and manager == "npm" else flags
        return " ".join(x for x in (manager, "run", script, flags) if x)
    if manager == "pnpm":
        run = f"pnpm --filter {package} run {script}"
    elif manager == "yarn":
        run = f"yarn workspace {package} run {script}"
    elif manager == "bun":
        run = f"bun run --filter {package} {script}"
    else:
        run, flags = f"npm run {script} --workspace {package}", ("-- " + flags) if flags else ""
    return f"{run} {flags}".strip()


def workspace_roots(have: set, read: Callable[[str], str], listdir: Callable[[str], list[str]]) -> list[str]:
    patterns: list[str] = []
    try:
        declared = json.loads(read("package.json")).get("workspaces", []) if "package.json" in have else []
        patterns += declared.get("packages", []) if isinstance(declared, dict) else declared
    except (ValueError, AttributeError, TypeError):
        pass
    patterns += re.findall(r"^\s*-\s*['\"]?([\w./*-]+)['\"]?\s*$", read("pnpm-workspace.yaml"), re.M) if "pnpm-workspace.yaml" in have else []
    patterns += [f"{d}/*" for d in _WORKSPACE_DIRS]
    found: list[str] = []
    for pattern in patterns:
        if not isinstance(pattern, str) or pattern.startswith(("/", "!")) or ".." in pattern.split("/"):
            continue
        parts = pattern.rstrip("/").split("/")
        if parts[-1] == "*" and len(parts) == 2 and "*" not in parts[0]:
            found += [f"{parts[0]}/{n}" for n in sorted(listdir(parts[0])) if re.fullmatch(r"[\w.-]+", n)]
        elif "*" not in pattern and re.fullmatch(r"[\w./-]+", pattern):
            found.append(pattern.rstrip("/"))
    return list(dict.fromkeys(found))


def _makefile(have: set, read: Callable[[str], str]) -> list[dict]:
    for name in ("GNUmakefile", "makefile", "Makefile"):
        if name not in have:
            continue
        text = read(name)
        out = []
        for target in ("dev", "run", "serve", "start"):
            match = re.search(rf"^{target}\s*:(?!=)[^\n]*\n((?:[\t ][^\n]*\n?)*)", text, re.M)
            if match:
                out.append(_item(f"make {target}", name, f"make {target}\n{match.group(1)}", target))
        return out
    return []
