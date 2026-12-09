"""Sprints in Jira, through Jira's REST API, because the Atlassian connector has no tool to create or close one.

The user's Atlassian credentials are asked for in the web app and kept here: the site URL, the account's email and an
API token, in an owner-only file outside every repo (`~/.config/pokepod/jira.env`, or the path in POKEPOD_JIRA_CREDENTIALS).
JIRA_BASE_URL, JIRA_EMAIL and JIRA_API_TOKEN in the environment take precedence over the file. The token is never
returned, logged, or put in an error message.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping

from pokepod import plugin_api as api

KEYS = ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN")
DEFAULT_FILE = Path("~/.config/pokepod/jira.env")
TIMEOUT_SECONDS = 20
MAX_HOPS = 12  # the most moves it will make to walk one issue to Done
_RANK = {"done": 0, "indeterminate": 1, "new": 2}  # which move leads furthest on


def credentials_path(env: Mapping[str, str]) -> Path:
    return Path(os.path.expanduser(env.get("POKEPOD_JIRA_CREDENTIALS") or str(DEFAULT_FILE)))


def _read_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for line in path.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() in KEYS:
                out[key.strip()] = value.strip()
    except OSError:
        pass
    return out


def _unix(iso: str | None) -> int | None:
    """Jira's ISO 8601 timestamp as Unix seconds, or None."""
    if not iso:
        return None
    try:
        return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def _sprint(s: dict) -> dict:
    return {"id": str(s.get("id", "")), "board_id": str(s.get("originBoardId", "")), "name": s.get("name", ""),
            "state": s.get("state", ""), "goal": s.get("goal") or None, "start_date": _unix(s.get("startDate")),
            "end_date": _unix(s.get("endDate")), "complete_date": _unix(s.get("completeDate"))}


def _summarize(parsed) -> str:
    """One line about an answer: a sprint, an issue's status, the moves it offers, a search, or the start of the rest."""
    if not parsed:
        return "no content"
    if isinstance(parsed, dict):
        if "transitions" in parsed:
            moves = [f'{t.get("name", "")} \u2192 {(t.get("to") or {}).get("name", "")}' for t in parsed["transitions"]]
            return f"{len(moves)} move(s): " + (", ".join(moves) or "none")
        if "issues" in parsed:
            return f'{len(parsed["issues"])} issue(s)'
        status = (parsed.get("fields") or {}).get("status") if isinstance(parsed.get("fields"), dict) else None
        if status:
            return f'status {status.get("name", "")} ({(status.get("statusCategory") or {}).get("key", "")})'
        if "id" in parsed and "name" in parsed:
            return f'sprint {parsed["id"]} "{parsed["name"]}"' + (f' is {parsed["state"]}' if parsed.get("state") else "")
    return json.dumps(parsed)[:160]


def _error_text(e: urllib.error.HTTPError) -> str:
    """What Jira said about a refusal: its error messages, shortened. A body that cannot be read is just empty."""
    try:
        data = json.loads(e.read() or b"{}")
    except Exception:
        return ""
    if isinstance(data, dict):
        parts = list(data.get("errorMessages") or []) + [f"{k}: {v}" for k, v in (data.get("errors") or {}).items()]
        if parts:
            return "; ".join(str(p) for p in parts)[:240]
    return ""


class JiraSprints:
    def __init__(self, env: Mapping[str, str] | None = None, opener: Callable = urllib.request.urlopen):
        self._env = dict(os.environ if env is None else env)
        self._open = opener
        self._listener: Callable[[dict], None] | None = None

    def observe(self, listener: Callable[[dict], None] | None) -> None:
        self._listener = listener

    def _report(self, **event) -> None:
        if self._listener is not None:
            try:
                self._listener(event)
            except Exception:  # watching must never break the call
                pass

    # --- the credentials ----------------------------------------------------------------------------------------

    def _credentials(self) -> dict[str, str]:
        found = _read_file(credentials_path(self._env))
        found.update({k: self._env[k] for k in KEYS if self._env.get(k)})
        return found

    def configured(self) -> bool:
        return all(self._credentials().get(k) for k in KEYS)

    def _points_file(self) -> Path:
        return credentials_path(self._env).with_name("jira-points-field")

    def points_field(self) -> str:
        """The id of this site's story points field, as set or as last found; "" when neither."""
        try:
            return self._env.get("JIRA_POINTS_FIELD") or self._points_file().read_text().strip()
        except OSError:
            return ""

    def save_points_field(self, value: str) -> None:
        value = value.strip()
        if value and not re.fullmatch(r"customfield_\d+", value):
            raise api.ContractError("the story points field looks like customfield_10016, or leave it empty to find it",
                                    retryable=False)
        path = self._points_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value + "\n")

    def save_credentials(self, site_url: str, email: str, token: str) -> None:
        site = site_url.strip().rstrip("/")
        email, token = email.strip(), token.strip()
        if not site.startswith("https://") or not urllib.parse.urlparse(site).hostname:
            raise api.ContractError("the Jira site must be an https address, like https://yourteam.atlassian.net",
                                    retryable=False)
        if not email or not token:
            raise api.ContractError("the email and the API token are both needed", retryable=False)
        self._request("GET", "/rest/api/3/myself", creds={"JIRA_BASE_URL": site, "JIRA_EMAIL": email,
                                                           "JIRA_API_TOKEN": token})  # raises if Jira refuses them
        path = credentials_path(self._env)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # owner-only from the first byte
        with os.fdopen(fd, "w") as f:
            f.write(f"JIRA_BASE_URL={site}\nJIRA_EMAIL={email}\nJIRA_API_TOKEN={token}\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    # --- the Settings box ---------------------------------------------------------------------------------------

    def public_values(self) -> dict[str, str]:
        """The saved site and email, for the form. The token is never returned."""
        c = self._credentials()
        return {"site": c.get("JIRA_BASE_URL", ""), "email": c.get("JIRA_EMAIL", ""), "only_mine": "yes",
                "points_field": self.points_field()}

    def status(self) -> str:
        c = self._credentials()
        if not self.configured():
            return "Not connected."
        return f"Connected as {c['JIRA_EMAIL']} at {c['JIRA_BASE_URL']}."

    def update(self, values: Mapping[str, str]) -> str:
        """Save from the Settings form. An empty token keeps the saved one, so the site or email can be changed alone."""
        token = (values.get("token") or "").strip() or self._credentials().get("JIRA_API_TOKEN", "")
        self.save_credentials(values.get("site", ""), values.get("email", ""), token)
        return "Jira connected."

    # --- Jira ---------------------------------------------------------------------------------------------------

    def _request(self, method: str, path: str, body: dict | None = None, creds: Mapping[str, str] | None = None) -> dict:
        creds = creds or self._credentials()
        if not all(creds.get(k) for k in KEYS):
            raise api.ContractError("Jira is not connected: enter the site, email and API token first", retryable=False)
        url = creds["JIRA_BASE_URL"].rstrip("/") + path
        basic = base64.b64encode(f"{creds['JIRA_EMAIL']}:{creds['JIRA_API_TOKEN']}".encode()).decode()
        headers = {"Authorization": f"Basic {basic}", "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        shown = json.dumps(body) if body is not None else ""  # never the headers: they carry the token
        began = time.monotonic()
        ms = lambda: int((time.monotonic() - began) * 1000)  # noqa: E731
        try:
            with self._open(req, timeout=TIMEOUT_SECONDS) as resp:
                raw = resp.read()
                parsed = json.loads(raw) if raw else {}
                self._report(method=method, path=path, request=shown, status=getattr(resp, "status", None),
                             reason=getattr(resp, "reason", "") or "", ms=ms(), summary=_summarize(parsed))
                return parsed
        except urllib.error.HTTPError as e:
            detail = _error_text(e)
            self._report(method=method, path=path, request=shown, status=e.code, reason=str(e.reason or ""), ms=ms(),
                         error=detail)
            hint = {401: " (the email or API token was refused)", 403: " (the account may not manage sprints)",
                    404: " (not found)"}.get(e.code, "")
            raise api.ContractError(f"Jira answered HTTP {e.code} for {method} {path}{hint}"
                                    + (f": {detail}" if detail else ""), retryable=e.code >= 500) from e
        except urllib.error.URLError as e:
            self._report(method=method, path=path, request=shown, status=None, ms=ms(),
                         error=f"could not reach Jira: {e.reason}")
            raise api.ContractError(f"could not reach Jira: {e.reason}", retryable=True) from e

    @staticmethod
    def _id(sprint_id: str) -> int:
        if not str(sprint_id).isdigit():
            raise api.ContractError(f"bad sprint id {sprint_id!r}", retryable=False)
        return int(sprint_id)

    def get_sprint(self, sprint_id: str) -> dict:
        return _sprint(self._request("GET", f"/rest/agile/1.0/sprint/{self._id(sprint_id)}"))

    def create_sprint(self, name: str, board_id: str, goal: str = "") -> dict:
        if not str(board_id).isdigit() or not name.strip():
            raise api.ContractError("a sprint needs a name and a numeric board id", retryable=False)
        body = {"name": name.strip(), "originBoardId": int(board_id)}
        if goal:
            body["goal"] = goal
        return _sprint(self._request("POST", "/rest/agile/1.0/sprint", body))

    def sprint_issues(self, sprint_id: str) -> list[dict]:
        """Every issue in the sprint, with its status: how the sprint's tickets stand before they are walked to Done."""
        found: list[dict] = []
        token = ""
        while True:
            query = {"jql": f"sprint = {self._id(sprint_id)} ORDER BY key ASC", "fields": "summary,status", "maxResults": "100"}
            if token:
                query["nextPageToken"] = token
            data = self._request("GET", "/rest/api/3/search/jql?" + urllib.parse.urlencode(query))
            for issue in data.get("issues") or []:
                f = issue.get("fields") or {}
                status = f.get("status") or {}
                found.append({"key": issue.get("key", ""), "summary": f.get("summary", ""), "status": status.get("name", ""),
                              "category": (status.get("statusCategory") or {}).get("key", "")})
            token = data.get("nextPageToken") or ""
            if not token:
                return found

    def finish_issue(self, key: str) -> dict:
        """Walk an issue through its workflow until it is Done. Jira only offers the moves from the status the issue is in,
        so at each step it takes the one that leads furthest on (a Done status, then an in-progress one, then a to-do one)
        to a status it has not been in. It stops if it is Done, if there is no move that leads anywhere new, or after
        MAX_HOPS moves."""
        path: list[str] = []
        if not re.fullmatch(r"[A-Z][A-Z0-9]+-\d+", key):
            return {"outcome": f"{key!r} is not an issue key", "path": path}
        try:
            status = (self._request("GET", f"/rest/api/3/issue/{key}?fields=status").get("fields") or {}).get("status") or {}
            path.append(status.get("name", ""))
            if (status.get("statusCategory") or {}).get("key") == "done":
                return {"outcome": "already done", "path": path}
            for _ in range(MAX_HOPS):
                transitions = self._request("GET", f"/rest/api/3/issue/{key}/transitions").get("transitions") or []
                forward = [t for t in transitions if (t.get("to") or {}).get("name", "") not in path]
                if not forward:
                    return {"outcome": f"stuck at {path[-1]}: Jira offers no move to a status it has not been in", "path": path}
                pick = min(forward, key=lambda t: (_RANK.get(((t.get("to") or {}).get("statusCategory") or {}).get("key"), 3),
                                                    (t.get("to") or {}).get("name", "").lower() != "done", str(t.get("id"))))
                self._request("POST", f"/rest/api/3/issue/{key}/transitions", {"transition": {"id": str(pick["id"])}})
                path.append((pick.get("to") or {}).get("name", ""))
                if ((pick.get("to") or {}).get("statusCategory") or {}).get("key") == "done":
                    return {"outcome": "moved", "path": path}
            return {"outcome": f"still not Done after {MAX_HOPS} moves (at {path[-1]})", "path": path}
        except api.ContractError as e:
            return {"outcome": str(e), "path": path}

    def complete_sprint(self, sprint_id: str) -> None:
        self._request("POST", f"/rest/agile/1.0/sprint/{self._id(sprint_id)}", {"state": "closed"})
