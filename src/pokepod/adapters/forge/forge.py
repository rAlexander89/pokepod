"""The GitLab forge, built into the core until its own plugin exists. GitHub is a plugin.

Calls go through the `glab` CLI, so it uses the login already set up on this machine.
"""

from __future__ import annotations

import json
import subprocess
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from typing import Protocol

from pokepod.application.ports.forge import Forge  # noqa: F401
from pokepod.domain.delivery.checks import pairs_state as checks_state  # noqa: F401

Runner = Callable[[list[str], Path], "subprocess.CompletedProcess[str]"]


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)


@dataclass
class GitLab:
    host: str  # the GitLab server this install uses; set per link in the config, never assumed
    runner: Runner = _run
    name: str = "gitlab"

    def _api(self, path: str, method: str = "GET", fields: dict | None = None) -> dict | list | None:
        argv = ["glab", "api", "--hostname", self.host, path]
        if method != "GET":
            argv += ["-X", method]
        for k, v in (fields or {}).items():
            argv += ["-f", f"{k}={v}"]
        proc = self.runner(argv, Path("."))
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip()[-300:] or f"glab api {path} failed")
        return json.loads(proc.stdout or "null")

    @staticmethod
    def _project(repo: str) -> str:
        return urllib.parse.quote(repo, safe="")

    @staticmethod
    def _mr_parts(url: str) -> tuple[str, str]:
        # https://host/group/project/-/merge_requests/12 -> ("group/project", "12")
        path = urllib.parse.urlparse(url).path.strip("/")
        project, _, rest = path.partition("/-/merge_requests/")
        return project, rest.split("/")[0]

    def pr_status(self, url: str) -> dict:
        try:
            project, iid = self._mr_parts(url)
            mr = self._api(f"/projects/{self._project(project)}/merge_requests/{iid}") or {}
            commits = self._api(f"/projects/{self._project(project)}/merge_requests/{iid}/commits") or []
            pipelines = mr.get("head_pipeline") or {}
            jobs = self._api(f"/projects/{self._project(project)}/pipelines/{pipelines.get('id')}/jobs") if pipelines.get("id") else []
        except RuntimeError as e:
            return {"ok": False, "error": str(e)}
        state = {"opened": "OPEN", "merged": "MERGED", "closed": "CLOSED"}.get(mr.get("state", ""), mr.get("state", "").upper())
        return {
            "ok": True, "state": state, "merged": mr.get("state") == "merged",
            "checks": checks_state([(j.get("status", ""), j.get("status", "")) for j in (jobs or [])]),
            "merge_state": mr.get("detailed_merge_status", ""), "head": mr.get("sha", ""),
            "commit_subjects": [c.get("title", "") for c in commits],
            "merge_sha": mr.get("merge_commit_sha") or mr.get("squash_commit_sha") or "",
        }

    def open_pr(self, repo: str, branch: str, title: str, body: str, base: str = "main") -> str:
        mr = self._api(f"/projects/{self._project(repo)}/merge_requests", "POST",
                       {"source_branch": branch, "target_branch": base, "title": title, "description": body})
        return (mr or {}).get("web_url", "")

    def retarget_pr(self, url: str, base: str) -> bool:
        try:
            project, iid = self._mr_parts(url)
            self._api(f"/projects/{self._project(project)}/merge_requests/{iid}", "PUT", {"target_branch": base})
            return True
        except RuntimeError:
            return False

    # Reading reviews and answering them is built for GitHub first.
    def pr_feedback(self, url: str) -> dict:
        return {"ok": False, "error": "reading reviews is not supported for GitLab yet"}

    def reply_to_review(self, url: str, item_key: str, body: str) -> bool:
        return False

    def comment_pr(self, url: str, body: str) -> bool:
        return False

    def rerequest_review(self, url: str) -> bool:
        return False

    def merge_pr(self, url: str) -> bool:
        try:
            project, iid = self._mr_parts(url)
            self._api(f"/projects/{self._project(project)}/merge_requests/{iid}/merge", "PUT")
            return True
        except RuntimeError:
            return False

    def runs(self, repo: str, branch: str) -> list[dict]:
        try:
            pipes = self._api(f"/projects/{self._project(repo)}/pipelines?ref={branch}&per_page=50") or []
        except RuntimeError:
            return []
        return [{"id": str(p.get("id", "")), "sha": p.get("sha", ""), "name": p.get("name") or "pipeline",
                 "status": "completed" if p.get("status") in ("success", "failed", "canceled", "skipped") else "in_progress",
                 "conclusion": {"success": "success", "failed": "failure", "canceled": "cancelled"}.get(p.get("status", ""), ""),
                 "url": p.get("web_url", "")} for p in pipes]

    def jobs(self, repo: str, run_id: str) -> list[dict]:
        try:
            jobs = self._api(f"/projects/{self._project(repo)}/pipelines/{run_id}/jobs") or []
        except RuntimeError:
            return []
        return [{"id": str(j.get("id", "")), "name": j.get("name", ""),
                 "conclusion": {"success": "success", "failed": "failure"}.get(j.get("status", ""), ""),
                 "url": j.get("web_url", "")} for j in jobs]

    def workflows(self, repo: str) -> list[dict]:
        return []  # GitLab has one pipeline per project; there is no workflow to choose

    def dispatch(self, repo: str, workflow: str, sha: str) -> bool:
        try:
            self._api(f"/projects/{self._project(repo)}/pipeline", "POST",
                      {"ref": "main", "variables[0][key]": "COMMIT", "variables[0][value]": sha})
            return True
        except RuntimeError:
            return False

    def job_messages(self, repo: str, job_id: str) -> list[str]:
        try:
            j = self._api(f"/projects/{self._project(repo)}/jobs/{job_id}") or {}
        except RuntimeError:
            return []
        return [j.get("failure_reason", "")] if j.get("failure_reason") else []


def for_url(url: str, *, runner: Runner = _run) -> Forge:
    """The GitLab forge for a merge request link. GitHub links are read by the GitHub plugin, not here."""
    host = urllib.parse.urlparse(url).hostname or ""
    if host in ("", "github.com"):
        raise ValueError("GitHub pull requests are read by the GitHub source-control plugin, not the core")
    return GitLab(host=host, runner=runner)


def for_repo(forge_name: str, *, host: str | None = None) -> Forge:
    if forge_name != "gitlab":
        raise ValueError(f"{forge_name!r} is not a forge the core builds; its plugin provides it")
    if not host:
        raise ValueError("a GitLab forge needs its host from the config")
    return GitLab(host=host)
