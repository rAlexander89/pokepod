"""Sprints in Jira, through Jira's REST API, because the Atlassian connector has no tool to create or close one.

The user's Atlassian credentials are asked for in the web app and kept here: the site URL, the account's email and an
API token, in an owner-only file outside every repo (`~/.config/wf/jira.env`, or the path in WF_JIRA_CREDENTIALS).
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

from wf import plugin_api as api

KEYS = ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN")
DEFAULT_FILE = Path("~/.config/wf/jira.env")
TIMEOUT_SECONDS = 20


def credentials_path(env: Mapping[str, str]) -> Path:
    return Path(os.path.expanduser(env.get("WF_JIRA_CREDENTIALS") or str(DEFAULT_FILE)))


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
    """One line about an answer: a sprint by id and name, or the start of whatever came back."""
    if not parsed:
        return "no content"
    if isinstance(parsed, dict) and "id" in parsed and "name" in parsed:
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
        return {"site": c.get("JIRA_BASE_URL", ""), "email": c.get("JIRA_EMAIL", "")}

    def status(self) -> str:
        c = self._credentials()
        if not self.configured():
            return "Not connected."
        return f"Connected as {c['JIRA_EMAIL']} at {c['JIRA_BASE_URL']}."

    def update(self, values: Mapping[str, str]) -> str:
        """Save from the Settings form. An empty token keeps the saved one, so the site or email can be changed alone."""
        token = (values.get("token") or "").strip() or self._credentials().get("JIRA_API_TOKEN", "")
        self.save_credentials(values.get("site", ""), values.get("email", ""), token)
        return "Jira connected. wf can now create and close sprints."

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

    def finish_issues(self, keys: list[str]) -> dict[str, str]:
        """Move each issue to a Done status with Jira's transition API: read the issue's status, and if it is not already
        in the Done category, take the transition that leads to one (the one named Done if there are several)."""
        out: dict[str, str] = {}
        for key in keys:
            if not re.fullmatch(r"[A-Z][A-Z0-9]+-\d+", key):
                out[key] = f"{key!r} is not an issue key"
                continue
            try:
                issue = self._request("GET", f"/rest/api/3/issue/{key}?fields=status")
                status = (issue.get("fields") or {}).get("status") or {}
                if (status.get("statusCategory") or {}).get("key") == "done":
                    out[key] = "already done"
                    continue
                transitions = self._request("GET", f"/rest/api/3/issue/{key}/transitions").get("transitions") or []
                to_done = [t for t in transitions if ((t.get("to") or {}).get("statusCategory") or {}).get("key") == "done"]
                if not to_done:
                    out[key] = f"Jira has no transition to a Done status from {status.get('name', 'its status')}"
                    continue
                pick = next((t for t in to_done if (t.get("to") or {}).get("name", "").lower() == "done"), to_done[0])
                self._request("POST", f"/rest/api/3/issue/{key}/transitions", {"transition": {"id": str(pick["id"])}})
                out[key] = "moved"
            except api.ContractError as e:
                out[key] = str(e)
        return out

    def complete_sprint(self, sprint_id: str) -> None:
        self._request("POST", f"/rest/agile/1.0/sprint/{self._id(sprint_id)}", {"state": "closed"})
