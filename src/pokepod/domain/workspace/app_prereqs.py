"""What running an app takes, and whether each thing is there. Pure.

A prerequisite is a thing to check and fix, not a reason to avoid a script: an expired cloud login, Docker not running, a
container that is not up, a variable that is not set. `evaluate` asks a probe (see adapters/env/prereqs.py) and returns one
row each with the exact fix and who does it. Credentials are never read: the probe says "live" or "expired", variables are
reported by name only, and nothing here holds a value.
"""

from __future__ import annotations

import re

MET, MISSING, CONFIRM = "met", "missing", "confirm"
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
        elif kind == "env":
            ok = p["name"] in probe.env_names()
            rows.append(_row("env", f"{p['name']} is set", MET if ok else MISSING,
                             "" if ok else f"Set `{p['name']}` in your environment or `.env.local`.", p))
    return rows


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
    return [r for r in rows if r["state"] != MET]


def ask(rows: list[dict]) -> str:
    """The sentence a flag or a failed try gives: what to do, one thing at a time, names only."""
    todo = [r["fix"] for r in unmet(rows) if r["fix"]]
    return " ".join(todo)
