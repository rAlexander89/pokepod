"""GitHub, through the `gh` CLI, so it uses the login already set up on this machine.

Nothing here is written for the core. The class implements the source-control port by its method names and shapes.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .checks import pairs_state as checks_state
from .reviews import check_items, decode_pages, feedback, merge_criteria, policy, pr_parts, reviewers_to_ask

Runner = Callable[[list[str], Path], "subprocess.CompletedProcess[str]"]


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
    # A `gh` call that hangs would hang the page that asked for it, so it ends after a minute and raises.
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False, timeout=60)


_listings: dict[tuple, tuple[str, list[dict]]] = {}  # (runner, repo) -> (ETag, what it answered)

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

    def recent_prs(self, repo: str) -> list[dict]:
        """The repo's pull requests changed most recently, in one request. It carries the last answer's tag, so GitHub
        answers "unchanged" without spending any of the rate limit."""
        tag, kept = _listings.get((self.runner, repo), ("", []))
        argv = ["gh", "api", "-i", f"repos/{repo}/pulls?state=all&sort=updated&direction=desc&per_page=100"]
        proc = self.runner(argv + (["-H", f"If-None-Match: {tag}"] if tag else []), Path("."))
        head, _, body = (proc.stdout or "").replace("\r\n", "\n").partition("\n\n")
        status = head.split("\n", 1)[0].split()
        if tag and ((len(status) > 1 and status[1] == "304") or "HTTP 304" in (proc.stderr or "")):
            return kept  # gh calls "not modified" an error; it is the answer we hoped for
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or "gh failed").strip()[-200:])
        found = [{"url": p["html_url"], "state": "OPEN" if p["state"] == "open" else "CLOSED", "merged": bool(p.get("merged_at")),
                  "branch": (p.get("head") or {}).get("ref", ""), "base": (p.get("base") or {}).get("ref", ""),
                  "title": p.get("title", "")} for p in json.loads(body or "[]")]
        fresh = next((line.split(":", 1)[1].strip() for line in head.split("\n") if line.lower().startswith("etag:")), "")
        _listings[(self.runner, repo)] = (fresh, found)
        return found

    def open_pr(self, repo: str, branch: str, title: str, body: str, base: str = "main") -> str:
        proc = self.runner(["gh", "pr", "create", "--repo", repo, "--base", base, "--head", branch,
                            "--title", title, "--body", body], Path("."))
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip()[-300:])
        return proc.stdout.strip().splitlines()[-1]

    def retarget_pr(self, url: str, base: str) -> bool:
        return self.runner(["gh", "pr", "edit", url, "--base", base], Path(".")).returncode == 0

    # --- reviews: what reviewers said, and the answers --------------------------------------------------

    def _api(self, path: str, *, method: str = "GET", body: str | None = None, paginate: bool = False,
             fields: list[tuple[str, str]] | None = None):
        argv = ["gh", "api", path] + (["--paginate"] if paginate else []) + (["-X", method] if method != "GET" else [])
        if body is not None:
            argv += ["-f", f"body={body}"]
        for name, value in fields or []:
            argv += ["-f", f"{name}={value}"]
        proc = self.runner(argv, Path("."))
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or f"gh api {path} failed").strip()[-300:])
        return decode_pages(proc.stdout) if paginate else json.loads(proc.stdout or "{}")

    def _try(self, path: str, empty):
        """A read that may be refused (branch protection needs admin rights): what it said, or `empty`."""
        try:
            return self._api(path)
        except (RuntimeError, ValueError):
            return empty

    def pr_feedback(self, url: str) -> dict:
        """The pull request's review state and the reviewers' words, with the signed-in user's own and bots' left out."""
        parts = pr_parts(url)
        if parts is None:
            return {"ok": False, "error": f"not a GitHub pull request address: {url}"}
        owner, repo, number = parts
        base = f"repos/{owner}/{repo}"
        try:
            view = self.runner(["gh", "pr", "view", url, "--json", "state,reviewDecision,mergeStateStatus,isDraft,"
                                "baseRefName,headRefOid,statusCheckRollup"], Path("."))
            if view.returncode != 0:
                raise RuntimeError((view.stderr or "gh pr view failed").strip()[-300:])
            data = json.loads(view.stdout or "{}")
            out = feedback(data, str(self._api("user").get("login", "")),
                           self._api(f"{base}/pulls/{number}/reviews", paginate=True),
                           self._api(f"{base}/pulls/{number}/comments", paginate=True),
                           self._api(f"{base}/issues/{number}/comments", paginate=True))
            branch, head = str(data.get("baseRefName") or ""), str(data.get("headRefOid") or "")
            quoted = urllib.parse.quote(branch, safe="")
            rules = policy(self._try(f"{base}/rules/branches/{quoted}", []) if branch else [],
                           self._try(f"{base}/branches/{quoted}/protection", {}) if branch else {})
            crit = merge_criteria(data, rules, out["approvals"], out["changes_requested"])
            out.update(base=branch, head=head, policy=rules, ready=crit["ready"], blockers=crit["blockers"],
                       merge_state=crit["merge_state"])
            if not crit["ready"]:  # a failing check is work for the pod, like a reviewer's comment
                out["items"] = out["items"] + check_items(crit["checks"], head)
            return out
        except (RuntimeError, ValueError) as e:
            return {"ok": False, "error": str(e)}

    def reply_to_review(self, url: str, item_key: str, body: str) -> bool:
        """Answer one item: an inline comment gets a reply in its thread; a review or a conversation comment gets a
        comment on the pull request."""
        parts = pr_parts(url)
        kind, _, ident = item_key.partition(":")
        if parts is None or not ident.isdigit():
            return False
        owner, repo, number = parts
        path = (f"repos/{owner}/{repo}/pulls/{number}/comments/{ident}/replies" if kind == "inline"
                else f"repos/{owner}/{repo}/issues/{number}/comments")
        try:
            self._api(path, method="POST", body=body)
            return True
        except RuntimeError:
            return False

    def rerequest_review(self, url: str) -> bool:
        """Ask everyone who reviewed (except the author and bots) to look again. False when nobody reviewed, or GitHub
        refused."""
        parts = pr_parts(url)
        if parts is None:
            return False
        owner, repo, number = parts
        try:
            view = self.runner(["gh", "pr", "view", url, "--json", "author"], Path("."))
            author = (json.loads(view.stdout or "{}").get("author") or {}).get("login", "") if view.returncode == 0 else ""
            names = reviewers_to_ask(self._api(f"repos/{owner}/{repo}/pulls/{number}/reviews", paginate=True), author)
            if not names:
                return False
            self._api(f"repos/{owner}/{repo}/pulls/{number}/requested_reviewers", method="POST",
                      fields=[("reviewers[]", n) for n in names])
            return True
        except (RuntimeError, ValueError):
            return False

    def comment_pr(self, url: str, body: str) -> bool:
        parts = pr_parts(url)
        if parts is None:
            return False
        try:
            self._api(f"repos/{parts[0]}/{parts[1]}/issues/{parts[2]}/comments", method="POST", body=body)
            return True
        except RuntimeError:
            return False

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
