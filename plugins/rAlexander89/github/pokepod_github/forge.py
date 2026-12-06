"""GitHub, through the `gh` CLI, so it uses the login already set up on this machine.

Nothing here is written for the core. The class implements the source-control port by its method names and shapes.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .checks import pairs_state as checks_state

Runner = Callable[[list[str], Path], "subprocess.CompletedProcess[str]"]


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
    # A `gh` call that hangs would hang the page that asked for it, so it ends after a minute and raises.
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False, timeout=60)


WORKFLOWS_TTL = 60.0  # seconds; a repo's workflows change rarely, and listing them takes one `gh` call per workflow
_workflows: dict[tuple, tuple[float, list[dict]]] = {}


@dataclass
class GitHub:
    runner: Runner = _run
    name: str = "github"

    def pr_status(self, url: str) -> dict:
        proc = self.runner(["gh", "pr", "view", url, "--json",
                            "state,mergedAt,mergeStateStatus,statusCheckRollup,headRefOid,commits,mergeCommit"], Path("."))
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or "gh failed").strip()[-200:]}
        data = json.loads(proc.stdout or "{}")
        rollup = data.get("statusCheckRollup") or []
        return {
            "ok": True, "state": data.get("state", ""), "merged": bool(data.get("mergedAt")),
            "checks": checks_state([(c.get("status", ""), c.get("conclusion", "")) for c in rollup]),
            "merge_state": data.get("mergeStateStatus", ""), "head": data.get("headRefOid", ""),
            "commit_subjects": [c.get("messageHeadline", "") for c in data.get("commits") or []],
            "merge_sha": (data.get("mergeCommit") or {}).get("oid", ""),
        }

    def open_pr(self, repo: str, branch: str, title: str, body: str, base: str = "main") -> str:
        proc = self.runner(["gh", "pr", "create", "--repo", repo, "--base", base, "--head", branch,
                            "--title", title, "--body", body], Path("."))
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip()[-300:])
        return proc.stdout.strip().splitlines()[-1]

    def retarget_pr(self, url: str, base: str) -> bool:
        return self.runner(["gh", "pr", "edit", url, "--base", base], Path(".")).returncode == 0

    def merge_pr(self, url: str) -> bool:
        return self.runner(["gh", "pr", "merge", url, "--merge"], Path(".")).returncode == 0

    def runs(self, repo: str, branch: str) -> list[dict]:
        proc = self.runner(["gh", "run", "list", "--repo", repo, "--branch", branch, "--limit", "50",
                            "--json", "databaseId,headSha,name,status,conclusion,url"], Path("."))
        if proc.returncode != 0:
            return []
        out = []
        for r in json.loads(proc.stdout or "[]"):
            out.append({"id": str(r.get("databaseId", "")), "sha": r.get("headSha", ""), "name": r.get("name", ""),
                        "status": (r.get("status") or "").lower(),
                        "conclusion": (r.get("conclusion") or "").lower(), "url": r.get("url", "")})
        return out

    def jobs(self, repo: str, run_id: str) -> list[dict]:
        proc = self.runner(["gh", "run", "view", run_id, "--repo", repo, "--json", "jobs"], Path("."))
        return [{"id": str(j.get("databaseId", "")), "name": j.get("name", ""),
                 "status": (j.get("status") or "").lower(), "started": j.get("startedAt") or "",
                 "conclusion": (j.get("conclusion") or "").lower(), "url": j.get("url", ""),
                 "steps": [{"name": s.get("name", ""), "status": (s.get("status") or "").lower(),
                            "conclusion": (s.get("conclusion") or "").lower()} for s in j.get("steps") or []]}
                for j in json.loads(proc.stdout or "{}").get("jobs", [])]

    def job_messages(self, repo: str, job_id: str) -> list[str]:
        proc = self.runner(["gh", "api", f"repos/{repo}/check-runs/{job_id}/annotations"], Path("."))
        return [a.get("message", "") for a in json.loads(proc.stdout or "[]")]

    def workflows(self, repo: str) -> list[dict]:
        """Every active workflow, and whether it can be started by hand and takes a `commit` input."""
        key = (repo, id(self.runner))
        hit = _workflows.get(key)
        if hit and time.monotonic() - hit[0] < WORKFLOWS_TTL:
            return [dict(w) for w in hit[1]]
        found = self._read_workflows(repo)
        if found:
            _workflows[key] = (time.monotonic(), found)
        return [dict(w) for w in found]

    def _read_workflows(self, repo: str) -> list[dict]:
        proc = self.runner(["gh", "workflow", "list", "--repo", repo, "--json", "name,path,state"], Path("."))
        if proc.returncode != 0:
            return []
        active = [w for w in json.loads(proc.stdout or "[]") if w.get("state") == "active"]

        def inspect(w: dict) -> dict:
            file = (w.get("path") or "").rsplit("/", 1)[-1]
            view = self.runner(["gh", "workflow", "view", file, "--repo", repo, "--yaml"], Path("."))
            text = view.stdout if view.returncode == 0 else ""
            return {"file": file, "name": w.get("name", ""),
                    "dispatchable": bool(re.search(r"^\s*workflow_dispatch\s*:", text, re.M)),
                    "takes_commit": bool(re.search(r"^\s+commit\s*:", text, re.M))}

        if not active:
            return []
        with ThreadPoolExecutor(max_workers=min(8, len(active))) as pool:  # one `gh` call per workflow, side by side
            return list(pool.map(inspect, active))

    def dispatch(self, repo: str, workflow: str, sha: str) -> bool:
        info = next((w for w in self.workflows(repo) if w["file"] == workflow), None)
        if info is None or not info["dispatchable"]:
            return False
        argv = ["gh", "workflow", "run", workflow, "--repo", repo, "--ref", "main"]
        if info["takes_commit"]:
            argv += ["-f", f"commit={sha}"]
        return self.runner(argv, Path(".")).returncode == 0
