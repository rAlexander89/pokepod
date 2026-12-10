"""The install `pokepod update` would change: what it is, whether it is safe to move, and running the commands that move it.

Everything that shells out for an update is here (git, pip, pipx, uv, and Pokepod itself run in the install's own
Python), behind one `run`. `detect` reads how pip recorded the install (`direct_url.json`, the file PEP 610 specifies:
where the code was installed from and whether it is editable), then asks git two things about that checkout: whether
tracked files changed, and where it points.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlparse

from pokepod.domain.workspace import update_plan as plans

REPOSITORY = "rAlexander89/pokepod"
STEP_TIMEOUT = 1200  # seconds: an install that has to build a browser dependency can be slow


class SystemInstall:
    def __init__(self, *, run: Callable = subprocess.run, python: str = "", prefix: str = "", source_file: str = "",
                 dist: Callable = importlib.metadata.distribution, which: Callable = None):
        self._run = run
        self._python = python or sys.executable
        self._prefix = prefix or sys.prefix
        self._source = source_file or __file__
        self._dist = dist
        import shutil
        self._which = which or shutil.which

    # --- what is installed ---------------------------------------------------------------------------------------------

    def _recorded(self) -> tuple[str, bool]:
        """(the directory the code was installed from, whether it is editable), from pip's own record. ('', True) if unknown."""
        try:
            raw = self._dist("pokepod").read_text("direct_url.json")
        except importlib.metadata.PackageNotFoundError:
            return "", True
        if not raw:
            return "", True
        try:
            data = json.loads(raw)
        except ValueError:
            return "", True
        url = urlparse(str(data.get("url", "")))
        path = unquote(url.path) if url.scheme == "file" else ""
        return path, bool((data.get("dir_info") or {}).get("editable", False))

    def _checkout_above_source(self) -> str:
        """For a plain `python -m pokepod` from a clone that was never installed: the clone above the source file."""
        here = Path(self._source).resolve()
        for parent in here.parents:
            if (parent / ".git").exists() and (parent / "pyproject.toml").exists():
                return str(parent)
        return ""

    def _git(self, root: str, *args: str) -> tuple[int, str]:
        done = self._run(["git", "-C", root, *args], capture_output=True, text=True, timeout=60)
        return done.returncode, (done.stdout or "").strip()

    def detect(self) -> plans.InstallInfo:
        root, editable = self._recorded()
        if not root or not os.path.isdir(root):
            root = self._checkout_above_source()
        if not root or not os.path.isdir(os.path.join(root, ".git")):
            return plans.InstallInfo(python=self._python, why="the code was not installed from a git checkout of the repository "
                                                              "(there is no checkout to move)")
        prefix = self._prefix.replace(os.sep, "/")
        kind = plans.PIPX if "/pipx/venvs/" in prefix else plans.UV_TOOL if "/uv/tools/" in prefix else plans.EDITABLE
        uv = ""
        if kind == plans.UV_TOOL:
            uv = self._which("uv") or ""
            if not uv:
                return plans.InstallInfo(root=root, python=self._python, why="it was installed with uv tool, and uv is not on PATH")
        if kind == plans.PIPX and not self._which("pipx"):
            return plans.InstallInfo(root=root, python=self._python, why="it was installed with pipx, and pipx is not on PATH")
        try:
            code, status = self._git(root, "status", "--porcelain", "--untracked-files=no")
            _, branch = self._git(root, "symbolic-ref", "--short", "-q", "HEAD")
            ref = branch
            if not ref:
                _, ref = self._git(root, "describe", "--tags", "--exact-match")
            if not ref:
                _, ref = self._git(root, "rev-parse", "--short", "HEAD")
            _, remote = self._git(root, "remote", "get-url", "origin")
        except (OSError, subprocess.SubprocessError) as e:
            return plans.InstallInfo(root=root, python=self._python, why=f"git could not be run ({e})")
        if code != 0:
            return plans.InstallInfo(root=root, python=self._python, why="git could not read the checkout")
        return plans.InstallInfo(kind=kind, root=root, python=self._python, editable=editable, dirty=bool(status), ref=ref,
                                 remote_ok=REPOSITORY.lower() in remote.lower(), uv=uv)

    # --- doing it ----------------------------------------------------------------------------------------------------

    def run(self, argv: tuple) -> tuple[int, str]:
        try:
            done = self._run(list(argv), capture_output=True, text=True, timeout=STEP_TIMEOUT, stdin=subprocess.DEVNULL)
        except FileNotFoundError:
            return 127, f"{argv[0]}: command not found"
        except subprocess.TimeoutExpired:
            return 124, f"{argv[0]} did not finish within {STEP_TIMEOUT // 60} minutes"
        except OSError as e:
            return 126, str(e)
        return done.returncode, ((done.stdout or "") + (done.stderr or ""))

    def changelog(self, root: str) -> str:
        try:
            return (Path(root) / "CHANGELOG.md").read_text(encoding="utf-8")
        except OSError:
            return ""
