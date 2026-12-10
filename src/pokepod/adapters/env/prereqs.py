"""Checks of what an app takes, run on this machine. Nothing here reads a credential or prints one.

`aws sts get-caller-identity --profile X` only says whether the login is live (its exit code is what is used; the account
it prints is dropped). Docker is asked `docker info`, and which containers run `docker ps`. Variables are looked for by NAME
in the environment and in the repo's `.env.local` / `.env` (only the names before `=` are read).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

_KEY = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", re.M)


def _declares_dependencies(package_json: Path) -> bool:
    try:
        data = json.loads(package_json.read_text(errors="replace")[:500_000])
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and any(data.get(k) for k in ("dependencies", "devDependencies", "optionalDependencies",
                                                               "workspaces"))


class Probe:
    def __init__(self, repo: str = ".", root: str = "", *, run=subprocess.run, environ=None):
        self._run, self._environ, self._repo, self._root = run, os.environ if environ is None else environ, repo, root
        self._names: set[str] | None = None

    def profile(self) -> str:
        return str(self._environ.get("AWS_PROFILE", ""))

    def _ok(self, args: list[str], timeout: float = 20.0, cwd: str | None = None):
        try:
            done = self._run(args, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, check=False,
                             **({"cwd": cwd} if cwd else {}))
            return done.returncode, (done.stdout or ""), (done.stderr or "")
        except FileNotFoundError:
            return None
        except (OSError, subprocess.SubprocessError):
            return 1, "", ""

    def aws_session(self, profile: str) -> str:
        """live, expired, none (no aws command) or not-signed-in. The identity it prints is never kept."""
        if not re.fullmatch(r"[\w.@-]+", profile or ""):
            return "not-signed-in"
        got = self._ok(["aws", "sts", "get-caller-identity", "--profile", profile, "--query", "Account", "--output", "text"])
        if got is None:
            return "none"
        code, _out, err = got
        if code == 0:
            return "live"
        return "expired" if re.search(r"expired|sso session|refresh", err, re.I) else "not-signed-in"

    def node_version(self) -> str:
        """The Node version an app started from the app's folder gets (`node --version` run there, so a version manager's
        per-folder choice counts), or "" when there is no `node`."""
        base = Path(os.path.expanduser(self._repo)) / self._root
        got = self._ok(["node", "--version"], timeout=10.0, cwd=str(base) if base.is_dir() else None)
        return got[1].strip() if got and got[0] == 0 else ""

    def deps_installed(self) -> bool:
        """Are the app's packages there? A `node_modules` where the app runs or at the repo root a workspace installs into, or
        Yarn's Plug'n'Play map (no `node_modules` at all); a package that declares no dependencies has nothing to install."""
        repo = Path(os.path.expanduser(self._repo))
        folders = (repo / self._root, repo)
        if any((f / "node_modules").is_dir() or (f / ".pnp.cjs").is_file() or (f / ".pnp.js").is_file() for f in folders):
            return True
        return not any(_declares_dependencies(f / "package.json") for f in folders)

    def docker_running(self) -> bool:
        got = self._ok(["docker", "info", "--format", "{{.ServerVersion}}"])
        return bool(got and got[0] == 0)

    def containers_up(self) -> set[str]:
        got = self._ok(["docker", "ps", "--format", "{{.Names}} {{.Image}}"])
        return {w.lower() for w in (got[1].split() if got and got[0] == 0 else [])}

    def env_names(self) -> set[str]:
        if self._names is None:
            names = set(self._environ)
            base = Path(os.path.expanduser(self._repo)) / self._root
            for f in (".env.local", ".env"):
                try:
                    names |= set(_KEY.findall((base / f).read_text(errors="replace")[:50_000]))
                except OSError:
                    pass
            self._names = names
        return self._names
