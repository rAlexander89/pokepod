"""Checks of what an app takes, run on this machine. Nothing here reads a credential or prints one.

`aws sts get-caller-identity --profile X` only says whether the login is live (its exit code is what is used; the account
it prints is dropped). Docker is asked `docker info`, and which containers run `docker ps`. Variables are looked for by NAME
in the environment and in the repo's `.env.local` / `.env` (only the names before `=` are read).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from pokepod.domain.workspace import node_version

_KEY = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", re.M)


def _declares_dependencies(package_json: Path) -> bool:
    try:
        data = json.loads(package_json.read_text(errors="replace")[:500_000])
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and any(data.get(k) for k in ("dependencies", "devDependencies", "optionalDependencies",
                                                               "workspaces"))


class Probe:
    def __init__(self, repo: str = ".", root: str = "", *, run=subprocess.run, environ=None, which=shutil.which,
                 nvm_dirs=None):
        self._run, self._environ, self._repo, self._root = run, os.environ if environ is None else environ, repo, root
        self._which = which
        self._nvm_dirs = nvm_dirs  # where nvm may be installed; None is the usual places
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

    def tool_present(self, name: str) -> bool:
        """Is this program on the PATH an app would start with?"""
        return bool(re.fullmatch(r"[\w.-]+", name or "") and self._which(name))

    def outputs_exist(self, paths: list[str], any_of: bool = False) -> bool:
        """Do the build folders exist in the repo, and hold something? Every one, or (any_of) at least one."""
        base = Path(os.path.expanduser(self._repo))

        def there(rel: str) -> bool:
            try:
                target = (base / rel).resolve()
                if base.resolve() not in target.parents and target != base.resolve():
                    return False
                return target.is_file() or (target.is_dir() and any(target.iterdir()))
            except OSError:
                return False

        found = [there(p) for p in paths if isinstance(p, str)]
        return bool(found) and (any(found) if any_of else all(found))

    def python_imports(self, interpreter: str, module: str, folder: str = "") -> bool | None:
        """Can the interpreter the app will run with import its framework? None when there is no such interpreter."""
        base = Path(os.path.expanduser(self._repo)) / (folder or self._root)
        if not re.fullmatch(r"[\w./-]+", interpreter or "") or not re.fullmatch(r"[\w.]+", module or ""):
            return None
        if interpreter in ("python", "python3") and (base / ".venv" / "bin" / "python").exists():
            interpreter = ".venv/bin/python"  # the checkout's own virtualenv is what a start uses (app_start.in_venv)
        program = str(base / interpreter) if "/" in interpreter else interpreter
        got = self._ok([program, "-c", f"import {module}"], timeout=15.0, cwd=str(base) if base.is_dir() else None)
        return None if got is None else got[0] == 0

    def bundle_ready(self, folder: str = "") -> bool:
        base = Path(os.path.expanduser(self._repo)) / (folder or self._root)
        got = self._ok(["bundle", "check"], timeout=30.0, cwd=str(base) if base.is_dir() else None)
        return bool(got and got[0] == 0)

    def node_plan(self, spec: str, source: str = "") -> dict | None:
        """{manager, version, installed, install, script}: which version manager could run the app under the Node the repo
        asks for, whether it has that version, and the command to get it. None when no manager is here or the spec names no
        one version. Nothing is installed or switched: this only asks."""
        version = node_version.concrete(spec)
        if not version:
            return None
        script = self._nvm_script()
        first = None
        for manager in node_version.manager_order(node_version.hint_of(source)):
            if not (script if manager == "nvm" else self._which(manager)):
                continue
            have = self._has_version(manager, version, script)
            plan = {"manager": manager, "version": version, "installed": have,
                    "install": node_version.install_command(manager, version), "script": script if manager == "nvm" else ""}
            if have:
                return plan
            first = first or plan
        return first

    def _nvm_script(self) -> str:
        """Where nvm's shell script is, since nvm is a shell function and not a program ("" when there is none)."""
        places = [str(self._environ.get("NVM_DIR") or "")]
        places += list(self._nvm_dirs) if self._nvm_dirs is not None else [
            os.path.join(os.path.expanduser("~"), ".nvm"), "/opt/homebrew/opt/nvm", "/usr/local/opt/nvm"]
        for place in places:
            path = os.path.join(place, "nvm.sh") if place else ""
            if path and os.path.isfile(path):
                return path
        return ""

    def _has_version(self, manager: str, version: str, script: str) -> bool:
        listing = {"fnm": ["fnm", "list"], "volta": ["volta", "list", "node", "--format", "plain"],
                   "mise": ["mise", "ls", "node", "--installed"], "asdf": ["asdf", "list", "nodejs"],
                   "nvm": ["bash", "-c", f". {shlex.quote(script)} && nvm ls --no-colors"]}.get(manager)
        got = self._ok(listing, timeout=20.0) if listing else None
        if not got or got[0] != 0:
            return False
        for have in re.findall(r"(\d+\.\d+\.\d+)", got[1]):
            if have == version or have.startswith(version + "."):
                return True
        return False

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
