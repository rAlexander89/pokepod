"""The commands that might start a repo's app, ranked, each with why. Pure.

A plain local web server comes first. A script that needs cloud credentials, asks for a stage name, or starts a whole stack
of containers is a candidate too (the person may know better) but ranks below every plain one, and says why. Only commands
built here from a fixed shape are returned: nothing written in the repo becomes the command except the package's own name.
"""

from __future__ import annotations

import json
import re
from typing import Callable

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
    seen: set[str] = set()
    unique = [c for c in found if not (c["command"] in seen or seen.add(c["command"]))]
    return sorted(unique, key=lambda c: (bool(c["concerns"]), not c["server"]))  # stable: the repo's own order is kept


def _item(command: str, source: str, script: str) -> dict:
    words = set(re.split(r"[\s&|;=]+", script))
    found = concerns(script)
    server = sorted(words & SERVERS)
    note = (f"starts a local web server ({server[0]})" if server else "a start script in the repo") if not found else found[0]
    return {"command": command, "source": source, "script": script, "concerns": found, "note": note, "server": bool(server)}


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
    for script in SCRIPTS:
        body = scripts.get(script)
        if not isinstance(body, str) or not body.strip():
            continue
        out.append(_item(_node_command(manager, script, body, "" if root else (name or f"./{rel}")), source, body))
    return out


def _node_command(manager: str, script: str, body: str, package: str) -> str:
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
                out.append(_item(f"make {target}", name, f"make {target}\n{match.group(1)}"))
        return out
    return []
