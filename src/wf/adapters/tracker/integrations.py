"""Provider clients. For the shell they only verify that a link resolves. Nothing here
writes to Jira or to any repo.

Internal repos are local git repositories. A repo check confirms the path is a git
repository on this machine.

Jira uses its REST API with the credentials in the environment:
    JIRA_BASE_URL   e.g. https://yourcompany.atlassian.net
    JIRA_EMAIL      the account the token belongs to
    JIRA_API_TOKEN  an API token for that account
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

from wf.application.ports.tracker import TrackerError
from wf.domain.workspace.config import BoardLink, RepoLink


@dataclass(frozen=True)
class Check:
    ok: bool
    detail: str


Runner = Callable[..., subprocess.CompletedProcess]


def check_repo(link: RepoLink, runner: Runner = subprocess.run) -> Check:
    """Confirm the linked path is a git repository on this machine."""
    proc = runner(["git", "-C", link.path, "rev-parse", "--is-bare-repository"],
                  capture_output=True, text=True)
    if proc.returncode != 0:
        return Check(False, f"not a git repository: {link.path}")
    kind = "bare" if proc.stdout.strip() == "true" else "worktree"
    return Check(True, f"{kind} repository at {link.path}")


class JiraClient:
    def __init__(self, env: dict[str, str] | None = None, opener=urllib.request.urlopen):
        self._env = env if env is not None else dict(os.environ)
        self._open = opener

    def configured(self) -> bool:
        return all(self._env.get(k) for k in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"))

    def _get(self, path: str) -> dict:
        return self._request("GET", path)

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        if not self.configured():
            raise JiraError("JIRA_BASE_URL, JIRA_EMAIL and JIRA_API_TOKEN must be set")
        base = self._env["JIRA_BASE_URL"].rstrip("/")
        url = f"{base}{path}"
        token = base64.b64encode(f"{self._env['JIRA_EMAIL']}:{self._env['JIRA_API_TOKEN']}".encode()).decode()
        headers = {"Authorization": f"Basic {token}", "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._open(req, timeout=15) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raise JiraError(f"HTTP {e.code} from {url}") from e
        except urllib.error.URLError as e:
            raise JiraError(f"could not reach Jira: {e.reason}") from e

    def complete_sprint(self, sprint_id: str) -> None:
        """Close an active sprint in Jira. The Atlassian connector has no tool for this, so it is the REST API."""
        if not str(sprint_id).isdigit():
            raise JiraError(f"bad sprint id {sprint_id!r}")
        self._request("POST", f"/rest/agile/1.0/sprint/{int(sprint_id)}", {"state": "closed"})

    def get_sprint(self, sprint_id: str) -> dict:
        """One sprint as Jira has it now, in the shape of a sync payload's sprint (dates in Unix seconds)."""
        if not str(sprint_id).isdigit():
            raise JiraError(f"bad sprint id {sprint_id!r}")
        s = self._request("GET", f"/rest/agile/1.0/sprint/{int(sprint_id)}")
        return {"id": str(s.get("id", sprint_id)), "board_id": str(s.get("originBoardId", "")), "name": s.get("name", ""),
                "state": s.get("state", ""), "goal": s.get("goal") or None, "start_date": _unix(s.get("startDate")),
                "end_date": _unix(s.get("endDate")), "complete_date": _unix(s.get("completeDate"))}

    def check_board(self, link: BoardLink) -> Check:
        try:
            body = self._get(f"/rest/agile/1.0/board/{link.ref}")
        except JiraError as e:
            return Check(False, str(e))
        return Check(True, body.get("name", "(unnamed board)"))

    def search_keys(self, jql: str, page_size: int = 100) -> list[str]:
        """Issue keys matching a JQL query, via /rest/api/3/search/jql (paged by nextPageToken)."""
        keys: list[str] = []
        token: str | None = None
        while True:
            q = {"jql": jql, "maxResults": str(page_size), "fields": "key"}
            if token:
                q["nextPageToken"] = token
            body = self._get("/rest/api/3/search/jql?" + urllib.parse.urlencode(q))
            keys.extend(issue["key"] for issue in body.get("issues", []))
            token = body.get("nextPageToken")
            if not token:
                return keys

    def get_issue_changelog(self, issue_key: str) -> dict:
        """The issue with its full changelog (status history), straight from the REST API."""
        return self._get(f"/rest/api/3/issue/{issue_key}?expand=changelog&fields=status,labels")


def _unix(iso: str | None) -> int | None:
    """Jira's ISO 8601 timestamp as Unix seconds, or None."""
    if not iso:
        return None
    from datetime import datetime
    try:
        return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


class JiraError(TrackerError):
    pass
