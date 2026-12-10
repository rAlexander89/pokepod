"""The machine the environment scout works on: the repo's candidates, the prerequisite checks, a scratch checkout to start the
app in, and the env files. Nothing here reads a value into anything a person or an agent sees.

The scratch checkout is a throwaway git worktree at HEAD with only the env files a person approved linked in (`env_files.carry`),
and its dependencies installed the way a ticket's checkout installs them. It is removed when the try ends.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
from pathlib import Path
from typing import Callable

from pokepod.adapters.env import app_probe, env_files
from pokepod.adapters.runner import deps
from pokepod.adapters.workspace.scratch import ScratchTrees
from pokepod.domain.workspace import app_docs, app_prereqs, scout as rules


class MachineEnvironment:
    def __init__(self, *, repo: str, parent: Path, candidates: Callable[[str], list[dict]], probe: Callable[[str, str], object],
                 read: Callable[[str], str], listdir: Callable[[str], list[str]], install_cmd: str = "",
                 prove=None, run=subprocess.run, install=None):
        self._repo = os.path.expanduser(repo)
        self._trees = ScratchTrees(Path(self._repo), parent)
        self._candidates, self._probe, self._read, self._listdir = candidates, probe, read, listdir
        self._install_cmd, self._prove, self._run = install_cmd, prove, run
        self._install_with = install
        self._root = ""
        self.install_failure: dict | None = None

    def candidates(self, root: str) -> list[dict]:
        self._root = root
        return self._candidates(root)

    def checks(self, cand: dict, confirmed: str) -> list[dict]:
        return app_prereqs.evaluate(cand.get("prereqs", []), self._probe(self._repo, self._root), cand["command"], confirmed)

    def start(self, command: str, tree: str) -> dict:
        """Start the way agents do (stdin closed, not a terminal) in the scratch checkout and prove it answers; the app is
        stopped when this returns."""
        res = (self._prove or app_probe.prove)(command, repo=tree, shoot=lambda *a, **k: "")
        if not res.get("ok") and self.install_failure:  # the install before it failed: that, not the script, is the cause
            res = {**res, "install": self.install_failure}
        return res

    @contextlib.contextmanager
    def tree(self, carry: dict):
        with self._trees.at("HEAD") as tree:
            env_files.carry(self._repo, str(tree), carry)
            self.install_failure = None
            try:
                (self._install_with or deps.ensure)(Path(tree), self._install_cmd)
            except Exception as e:  # the start still runs, but if it fails this is what it is told about
                why = getattr(e, "why", None)
                self.install_failure = ({"kind": why.kind, "line": why.line, "fix": why.fix} if why else
                                        {"kind": "other", "line": (str(e).splitlines() or [""])[0][:200], "fix": ""})
            yield str(tree)

    def untracked(self) -> list[str]:
        return env_files.untracked(self._repo)

    def names_in(self, path: str) -> list[str]:
        return env_files.names(self._repo, path)

    def secrets(self, paths: list[str]) -> set[str]:
        return env_files.secret_values(self._repo, paths)

    def signature(self, root: str) -> str:
        texts = app_docs.gather(root, self._read, self._listdir)
        scripts: dict = {}
        for path in ("package.json", f"{root}/package.json" if root else ""):
            if not path:
                continue
            try:
                data = json.loads(self._read(path) or "{}")
                if isinstance(data.get("scripts"), dict):
                    scripts[path] = data["scripts"]
            except (ValueError, AttributeError):
                continue
        extra = [t for t in (self._read(n) for n in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "Makefile")) if t]
        examples = sorted({n for p in (f"{root}/.env.example" if root else "", ".env.example") if p
                           for n in env_files.names(self._repo, p)})
        return rules.signature(texts + [("compose", "\n".join(extra))], scripts, examples)

    def commit(self) -> str:
        try:
            done = self._run(["git", "rev-parse", "--short", "HEAD"], cwd=self._repo, capture_output=True, text=True, timeout=10,
                             check=False)
            return done.stdout.strip() if done.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""
