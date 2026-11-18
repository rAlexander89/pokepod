"""GitHub, through the `gh` CLI, so it uses the login already set up on this machine.

Nothing here is written for the core. The class implements the source-control port by its method names and shapes.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .checks import pairs_state as checks_state

Runner = Callable[[list[str], Path], "subprocess.CompletedProcess[str]"]


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)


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
                 "conclusion": (j.get("conclusion") or "").lower(), "url": j.get("url", "")}
                for j in json.loads(proc.stdout or "{}").get("jobs", [])]

    def job_messages(self, repo: str, job_id: str) -> list[str]:
        proc = self.runner(["gh", "api", f"repos/{repo}/check-runs/{job_id}/annotations"], Path("."))
        return [a.get("message", "") for a in json.loads(proc.stdout or "[]")]

    def dispatch_prod(self, repo: str, sha: str) -> bool:
        proc = self.runner(["gh", "workflow", "run", "deploy-prod.yml", "--repo", repo, "-f", f"commit={sha}"], Path("."))
        return proc.returncode == 0
