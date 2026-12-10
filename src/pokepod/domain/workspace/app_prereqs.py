"""What running an app takes, and whether each thing is there. Pure.

A prerequisite is a thing to check and fix, not a reason to avoid a script: an expired cloud login, Docker not running, a
container that is not up, a variable that is not set. `evaluate` asks a probe (see adapters/env/prereqs.py) and returns one
row each with the exact fix and who does it. Credentials are never read: the probe says "live" or "expired", variables are
reported by name only, and nothing here holds a value.
"""

from __future__ import annotations

import re

from pokepod.domain.workspace import node_version

MET, MISSING, CONFIRM, NOTE = "met", "missing", "confirm", "note"  # a NOTE is to know or do, and never stops a start
_PRODUCTION = re.compile(r"(?:^|[-_./:])(?:prd|prod|production)(?:$|[-_./:])", re.I)
_PROFILE = re.compile(r"--profile[ =]([\w.@-]+)")


def looks_like_production(profile: str) -> bool:
    return bool(_PRODUCTION.search(profile or ""))


def profile_of(command: str, environ_profile: str) -> str:
    """The AWS profile an app will use: the one its command names, else the one in the environment."""
    m = _PROFILE.search(command or "")
    return m.group(1) if m else (environ_profile or "")


def evaluate(prereqs: list[dict], probe, command: str = "", confirmed: str = "") -> list[dict]:
    """[{kind, label, state, fix, detail, fixer}] for each prerequisite, in the order a person fixes them. `confirmed` is a
    production-looking profile the person already said to use."""
    rows: list[dict] = []
    docker_checked = False
    for p in prereqs:
        kind = p["kind"]
        if kind == "aws":
            rows.append(_aws(p, probe, command, confirmed))
        elif kind == "docker":
            running = probe.docker_running()
            if not docker_checked:
                docker_checked = True
                rows.append(_row("docker", "Docker is running", MET if running else MISSING,
                                 "" if running else "Start Docker (open Docker Desktop, or start the Docker service).", p))
            if running:
                up = probe.containers_up()
                for name in p.get("containers", []):
                    ok = any(name in u for u in up)
                    rows.append(_row("container", f"A {name} container is running", MET if ok else MISSING,
                                     "" if ok else f"Start the {name} container the README names (for example `docker compose up -d`).", p))
        elif kind == "node":
            row = _node(p, probe)
            if row:
                rows.append(row)
        elif kind == "tool":
            row = _tool(p, probe)
            if row:
                rows.append(row)
        elif kind == "deps":
            row = _deps(p, probe)
            if row:
                rows.append(row)
        elif kind == "build":
            rows.append(_build(p, probe))
        elif kind in ("seed", "migrate"):
            rows.append(_database_step(p))
        elif kind == "env":
            ok = p["name"] in probe.env_names()
            rows.append(_row("env", f"{p['name']} is set", MET if ok else MISSING,
                             "" if ok else f"Set `{p['name']}` in your environment or `.env.local`.", p))
    return rows


def _node(p: dict, probe) -> dict | None:
    """The Node version the repo asks for against the one this machine would run the app with. Nothing when the probe cannot
    say or the spec cannot be read exactly: an unknown is never reported as a mismatch."""
    ask = getattr(probe, "node_version", None)
    if ask is None:
        return None
    have = ask()
    spec = p.get("spec", "")
    if not have:
        return _row("node", "Node is not installed", MISSING,
                    f"Install Node {spec} (this repo asks for it in {p.get('source', 'its files')}).", p)
    actual = node_version.parse_actual(have)
    verdict = node_version.satisfies(actual, spec) if actual else None
    if verdict is None:
        return None
    if verdict:
        return _row("node", f"Node {have.lstrip('v')} matches {spec}", MET, "", p)
    plan = _node_plan(probe, spec, p.get("source", ""))
    if plan and plan["installed"]:  # a version manager has it: the app is started under it, whatever the shell has
        return _row("node", f"The repo asks for Node {spec}; Pokepod runs the app under it with {plan['manager']} "
                            f"(this machine's shell has {have.lstrip('v')})", MET, "", p, manager=plan["manager"])
    if plan:
        return _row("node", f"The repo asks for Node {spec}, this machine has {have.lstrip('v')}, and {plan['manager']} "
                            f"does not have it", MISSING,
                    f"Install it with `{plan['install']}` (Pokepod never installs Node for you), then try again. It is "
                    f"asked for in {p.get('source', 'the repo')}.", p, manager=plan["manager"])
    return _row("node", f"The repo asks for Node {spec}, this machine has {have.lstrip('v')}", MISSING,
                f"Switch to Node {spec} (`nvm use`, `fnm use` or `volta pin`; it is asked for in {p.get('source', 'the repo')}), "
                "then start Pokepod from that terminal so the app runs with it.", p)


def _node_plan(probe, spec: str, source: str = "") -> dict | None:
    ask = getattr(probe, "node_plan", None)
    try:
        return ask(spec, source) if ask else None
    except Exception:
        return None


TOOL_FIXES = {
    "python3": "Install Python 3 (https://www.python.org/downloads/).",
    "uv": "Install uv (https://docs.astral.sh/uv/).", "poetry": "Install Poetry (https://python-poetry.org/docs/).",
    "pipenv": "Install pipenv (`pip install pipenv`).",
    "bundle": "Install Ruby, then Bundler (`gem install bundler`).",
    "go": "Install Go (https://go.dev/dl/).",
    "air": "Install air (`go install github.com/air-verse/air@latest`).",
    "foreman": "Install foreman (`gem install foreman`).", "honcho": "Install honcho (`pip install honcho`).",
}


def _tool(p: dict, probe) -> dict | None:
    """A program the app is started with (`go`, `bundle`, `foreman`) is on this machine."""
    ask = getattr(probe, "tool_present", None)
    if ask is None or not re.fullmatch(r"[\w.-]+", p.get("name", "")):
        return None
    name = p["name"]
    ok = ask(name)
    return _row("tool", f"`{name}` is installed", MET if ok else MISSING, "" if ok else TOOL_FIXES.get(name, f"Install `{name}`."), p)


def _build(p: dict, probe) -> dict:
    """A package the app imports, built where the app expects it. A build that is missing is something Pokepod does before
    it starts the app (`auto`), so it is a note and not a stop; one it cannot do alone is said, with the command."""
    ask = getattr(probe, "outputs_exist", None)
    there = bool(ask(p.get("outputs", []), bool(p.get("any")))) if ask and p.get("outputs") else False
    command = p.get("command", "")
    if there:
        return _row("build", f"Built: {p['outputs'][0] if p.get('outputs') else command}", MET, "", p, command=command)
    if p.get("auto") and p.get("outputs"):
        return _row("build", f"Not built yet: Pokepod runs `{command}` before the app starts", NOTE,
                    "", p, command=command, badge="Pokepod builds it")
    return _row("build", f"The docs say to build first: `{command}`", NOTE,
                f"If the app fails with a missing file or module, run `{command}` once in the repo.", p, command=command,
                badge="to do")


def _database_step(p: dict) -> dict:
    """A seed or a migration. They change a database, so Pokepod does not run them and cannot tell whether they were done:
    this says they exist, with the command, for the person and the scout."""
    word = "Migrations" if p["kind"] == "migrate" else "Seed data"
    command = p.get("command", "")
    label = f"{word}: {p['why']}" if not command else f"{word} may need to run: `{command}`"
    fix = (f"If the app starts but its pages show database errors or no data, run `{command}` once; Pokepod does not run it for you."
           if command else "If the app starts but its pages show database errors or no data, do what this says; Pokepod does not run it.")
    return _row(p["kind"], label, NOTE, fix, p, command=command, badge="check")


def _deps(p: dict, probe) -> dict | None:
    if p.get("stack") == "python":
        return _python_deps(p, probe)
    if p.get("stack") == "ruby":
        ask = getattr(probe, "bundle_ready", None)
        if ask is None:
            return None
        ok = ask(p.get("folder", ""))
        return _row("deps", "The app's gems are installed", MET if ok else MISSING,
                    "" if ok else "Run `bundle install` in the app's folder, then try again.", p)
    ask = getattr(probe, "deps_installed", None)
    if ask is None:
        return None
    ok = ask()
    return _row("deps", "Dependencies are installed", MET if ok else MISSING,
                "" if ok else "Install the repo's dependencies (`pnpm install`, `yarn install` or `npm install`) in the repo, "
                              "then try again.", p)


def _python_deps(p: dict, probe) -> dict | None:
    """The framework can be imported by the interpreter the app will run with. A project managed by uv, Poetry or Pipenv
    installs for itself, so nothing is asked of it."""
    ask = getattr(probe, "python_imports", None)
    if ask is None or p.get("runner") or not re.fullmatch(r"[\w.-]+", p.get("module", "")):
        return None
    interpreter = p.get("interpreter") or "python3"
    ok = ask(interpreter, p["module"], p.get("folder", ""))
    if ok is None:
        return None
    return _row("deps", f"`{p['module']}` is installed for {interpreter}", MET if ok else MISSING,
                "" if ok else _python_install_hint(interpreter, p.get("manifest", ""), p.get("folder", "")), p)


def _python_install_hint(interpreter: str, manifest: str, folder: str) -> str:
    """The command that installs the app's packages, from the file the repo has. With the system python3 it makes a project
    virtualenv first: a Homebrew or Debian python refuses to install into itself, and the app then runs from `.venv`."""
    install = {"requirements.txt": "pip install -r requirements.txt", "pyproject.toml": "pip install -e ."}.get(manifest)
    if install is None:
        return (f"Install the app's Python packages (`{interpreter} -m pip install -r requirements.txt`, or the project's own "
                "way), then try again.")
    where = f"cd {folder} && " if folder and re.fullmatch(r"[\w./-]+", folder) else ""
    if interpreter == "python3":
        return (f"Make a virtualenv and install the packages: `{where}python3 -m venv .venv && .venv/bin/{install}`. "
                "The app is then started with `.venv/bin/python`. Then try again.")
    return f"Install the app's Python packages: `{where}{interpreter} -m {install}`. Then try again."


def _aws(p: dict, probe, command: str, confirmed: str) -> dict:
    profile = profile_of(command, probe.profile())
    if not profile:
        return _row("aws", "An AWS profile is chosen", MISSING,
                    "Choose the profile this app should use (set `AWS_PROFILE`), then run `aws sso login --profile <name>`.", p)
    if looks_like_production(profile) and profile != confirmed:
        return _row("aws", f"AWS profile {profile} looks like production", CONFIRM,
                    f"Pokepod will not start the app with `{profile}` unless you confirm it. Use a non-production profile, "
                    "or confirm this one.", p, profile=profile)
    state = probe.aws_session(profile)
    if state == "live":
        return _row("aws", f"Your AWS login for {profile} is live", MET, "", p, profile=profile)
    if state == "expired":
        return _row("aws", f"Your AWS login for {profile} has expired", MISSING,
                    f"Your AWS SSO session has expired. Run `aws sso login --profile {profile}`.", p, profile=profile)
    if state == "none":
        return _row("aws", "The AWS command is not installed", MISSING, "Install the AWS CLI, then run "
                    f"`aws sso login --profile {profile}`.", p, profile=profile, unknown=True)
    return _row("aws", f"Your AWS login for {profile} is not signed in", MISSING,
                f"Run `aws sso login --profile {profile}`.", p, profile=profile)


def _row(kind: str, label: str, state: str, fix: str, p: dict, **more) -> dict:
    return {"kind": kind, "label": label, "state": state, "fix": fix, "fixer": "person", "why": p.get("why", ""),
            "source": p.get("source", ""), **more}


def unmet(rows: list[dict]) -> list[dict]:
    """What stops a start: not what is only to know or to do (a build Pokepod runs, a seed the person may need)."""
    return [r for r in rows if r["state"] not in (MET, NOTE)]


def ask(rows: list[dict]) -> str:
    """The sentence a flag or a failed try gives: what to do, one thing at a time, names only."""
    todo = [r["fix"] for r in unmet(rows) if r["fix"]]
    return " ".join(todo)
