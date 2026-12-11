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

from pokepod.application.ports.tracker import TrackerError
from pokepod.domain.workspace.config import BoardLink, RepoLink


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
        return Check(False, _why_not(link.path, (proc.stderr or "").strip()))
    kind = "bare" if proc.stdout.strip() == "true" else "worktree"
    return Check(True, f"{kind} repository at {link.path}")


def _why_not(path: str, said: str) -> str:
    """Which of the things that can be wrong with a folder this one is."""
    if not os.path.exists(path):
        return f"{path} does not exist on this machine"
    if not os.path.isdir(path):
        return f"{path} is a file, not a folder"
    if not os.access(path, os.R_OK | os.X_OK):
        return f"Pokepod could not read {path}: this user lacks permission"
    if said and "not a git repository" not in said:
        return f"git could not open {path}: {said.splitlines()[0][:200]}"
    return f"{path} exists but is not a git repository"


def branch_of(path: str, runner: Runner = subprocess.run) -> str:
    """The branch checked out in a repo, or "" when git does not say."""
    proc = runner(["git", "-C", os.path.expanduser(path), "symbolic-ref", "--short", "-q", "HEAD"], capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def origin_of(path: str, runner: Runner = subprocess.run) -> str:
    """The address the repo pushes to by default, or "" when it has none."""
    proc = runner(["git", "-C", os.path.expanduser(path), "remote", "get-url", "origin"], capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ""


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


class JiraError(TrackerError):
    pass


def atlassian_connection(claude_bin: str | None, runner: Runner = subprocess.run) -> str:
    """"connected", "sign_in", "failing" or "missing": the Atlassian server as Claude Code lists it. Asking costs no tokens."""
    if not claude_bin:
        return "missing"
    try:
        listed = runner([claude_bin, "mcp", "list"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return "missing"
    lines = [l.lower() for l in (listed.stdout or "").splitlines() if "atlassian" in l.lower()]
    if any(l.rstrip().endswith("connected") and "not connected" not in l for l in lines):
        return "connected"
    if any("auth" in l for l in lines):
        return "sign_in"
    return "failing" if lines else "missing"


_NO_CONNECTION = {
    "sign_in": "Atlassian needs you to sign in again: open Claude Code and run /mcp",
    "failing": "Atlassian is set up in Claude Code but not answering: check it with /mcp",
}


def check_board_link(link: BoardLink, reader, connection: Callable[[], str]) -> Check:
    """A board link is fine when either way of reading Jira works: the API token, or the Atlassian connection in Claude
    Code that sync uses. The detail says which, or what to do."""
    token = getattr(reader, "configured", lambda: True)()
    by_token = reader.check_board(link) if token else None
    if by_token is not None and by_token.ok:
        return Check(True, f"{by_token.detail}, via the API token")
    state = connection()
    if state == "connected":
        return Check(True, f"{link.label or 'board ' + str(link.ref)}, via the Atlassian connection")
    if by_token is not None:
        why = by_token.detail
        if "HTTP 401" in why or "HTTP 403" in why:
            why = "Jira rejected the credentials: check JIRA_EMAIL and JIRA_API_TOKEN, and that the account can see the board"
        elif "HTTP 404" in why:
            why = f"Jira has no board {link.ref}, or this account cannot see it"
        return Check(False, why)
    return Check(False, _NO_CONNECTION.get(state, "Atlassian is not connected: run `pokepod init`, or set JIRA_BASE_URL, "
                                                  "JIRA_EMAIL and JIRA_API_TOKEN"))
