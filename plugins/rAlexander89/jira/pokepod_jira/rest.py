"""Jira's sync, observation and write calls over REST, with the credentials the Settings box saved.

This is the same data the Atlassian connector path produces (the shape in schema.SYNC_SCHEMA), read directly: no
Claude run, no connector sign-in, and nothing that depends on the connector's `/v1/mcp` endpoint.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import Any, Sequence

from pokepod import plugin_api as api

from .schema import problems, SYNC_SCHEMA
from .sprints import JiraSprints, _unix

SYNC_JQL = ("assignee = currentUser() AND (sprint in openSprints() "
            "OR (sprint is EMPTY AND statusCategory != Done)) ORDER BY key ASC")
DEFAULT_SPRINT_FIELD = "customfield_10020"  # what most sites use; the id differs between Jira sites, so it is looked up
SPRINT_SCHEMA = "com.pyxis.greenhopper.jira:gh-sprint"  # the type of Jira Software's Sprint field
FIELDS = ("summary,description,status,issuetype,priority,assignee,labels,project,updated,"
          "{sprint},{points}issuelinks,comment")
POINTS_NAMES = ("story points", "story point estimate")
USUAL_POINTS_FIELD = "customfield_10016"  # asked for when none is named so
KEY = re.compile(r"[A-Z][A-Z0-9]+-\d+")


def adf_text(node: Any) -> str:
    """Plain text from Jira's rich-text document format (or a plain string). Paragraphs and list items become lines."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        return node.get("text", "")
    if kind == "hardBreak":
        return "\n"
    if kind in ("mention", "emoji", "inlineCard"):
        attrs = node.get("attrs") or {}
        return str(attrs.get("text") or attrs.get("shortName") or attrs.get("url") or "")
    inner = "".join(adf_text(c) for c in node.get("content") or [])
    if kind in ("paragraph", "heading", "codeBlock", "listItem", "blockquote", "tableRow"):
        return inner + "\n"
    return inner


def _key(value: str) -> str:
    if not KEY.fullmatch(str(value)):
        raise api.ContractError(f"{value!r} is not an issue key", retryable=False)
    return str(value)


class JiraRest(JiraSprints):
    """Everything the board needs from Jira, over REST. Implements the TrackerClient port."""

    # --- the sync read -------------------------------------------------------------------------------------

    def _sprint_field(self) -> str:
        """The id of this site's Sprint field. It is a custom field, so its id is not the same on every Jira site. It is
        found by its type, or else by its name, and the usual id is used when the site has none or cannot be asked."""
        if not getattr(self, "_sprint_field_id", None):
            fields = self._field_list()
            if fields is None:
                return DEFAULT_SPRINT_FIELD  # not remembered, so the next sync asks again
            named = [f for f in fields if isinstance(f, dict) and f.get("name") == "Sprint" and f.get("id")]
            typed = [f for f in named if (f.get("schema") or {}).get("custom") == SPRINT_SCHEMA]
            found = (typed or named or [{}])[0].get("id")
            self._sprint_field_id = found or DEFAULT_SPRINT_FIELD
        return self._sprint_field_id

    def _field_list(self) -> list | None:
        """Jira's fields, asked for once; None when they cannot be read."""
        if getattr(self, "_fields_read", None) is None:
            try:
                self._fields_read = self._request("GET", "/rest/api/3/field")
            except api.ContractError:
                return None
        return self._fields_read

    def _find_points_field(self) -> str:
        """The set field, else the one Jira names for story points, remembered for next time; "" when there is none."""
        found = self.points_field()
        if found:
            return found
        fields = self._field_list()
        if fields is None:
            return ""
        named = {str(f.get("name", "")).lower(): str(f.get("id", "")) for f in fields if isinstance(f, dict)}
        found = next((named[n] for n in POINTS_NAMES if named.get(n)), "")
        if found:
            try:
                self.save_points_field(found)
            except (OSError, api.ContractError):
                pass  # found again next time
        return found

    def sync_payload(self, boards: Sequence[str] = ()) -> dict:
        """The user's tickets. With `boards`, only the sprints on those Jira boards are read, and a ticket whose open
        sprints are all on other boards is left out. With none, every open sprint the user is in is read."""
        wanted = {str(b) for b in boards}
        sprint_field = self._sprint_field()
        self._points = self._find_points_field()
        issues = self._search(SYNC_JQL, sprint_field)
        projects: dict[str, dict] = {}
        sprints: dict[str, dict] = {}
        tickets: list[dict] = []
        comments: list[dict] = []
        for issue in issues:
            f = issue.get("fields") or {}
            open_sprints = [s for s in f.get(sprint_field) or [] if isinstance(s, dict) and s.get("state") != "closed"]
            in_scope = [s for s in open_sprints if str(s.get("boardId", "")) in wanted] if wanted else open_sprints
            if open_sprints and not in_scope:
                continue  # all of its sprints are on boards that are not linked
            proj = f.get("project") or {}
            pkey = proj.get("key") or issue["key"].split("-")[0]
            entry = projects.setdefault(pkey, {"key": pkey, "name": proj.get("name") or pkey, "statuses": {}})
            status = f.get("status") or {}
            if status.get("name"):
                entry["statuses"].setdefault(status["name"], {
                    "name": status["name"], "category": _category(status), "source": "observed"})
            sprint_id = None
            chosen = None
            for s in in_scope:
                sprints[str(s["id"])] = {
                    "id": str(s["id"]), "board_id": str(s.get("boardId", "")), "name": s.get("name", ""),
                    "state": s.get("state", ""), "goal": s.get("goal") or None, "start_date": _unix(s.get("startDate")),
                    "end_date": _unix(s.get("endDate")), "complete_date": _unix(s.get("completeDate"))}
                if chosen is None or (s.get("state") == "active" and chosen != "active"):
                    chosen, sprint_id = s.get("state"), str(s["id"])
            assignee = f.get("assignee") or {}
            points = f.get(self._points or USUAL_POINTS_FIELD)
            tickets.append({
                "key": issue["key"], "project_key": pkey, "jira_id": str(issue.get("id", "")),
                "summary": f.get("summary") or "", "description": adf_text(f.get("description")).strip() or None,
                "acceptance": "", "issue_type": (f.get("issuetype") or {}).get("name"),
                "priority": (f.get("priority") or {}).get("name"),
                "points": points if isinstance(points, (int, float)) and not isinstance(points, bool) else None,
                "assignee_id": assignee.get("accountId"), "assignee_name": assignee.get("displayName"),
                "status": status.get("name") or "", "status_category": (status.get("statusCategory") or {}).get("key"),
                "labels": list(f.get("labels") or []), "sprint_id": sprint_id, "updated": _unix(f.get("updated")),
                "links": [x for x in map(_link, f.get("issuelinks") or []) if x]})
            for c in ((f.get("comment") or {}).get("comments") or []):
                created = _unix(c.get("created"))
                if created is None:
                    continue
                comments.append({"ticket_key": issue["key"], "jira_comment_id": str(c.get("id", "")),
                                 "author": (c.get("author") or {}).get("displayName"),
                                 "body": adf_text(c.get("body")).strip(), "created": created,
                                 "updated": _unix(c.get("updated"))})
        for pkey, entry in projects.items():
            for name, category in self._workflow_statuses(pkey).items():
                entry["statuses"].setdefault(name, {"name": name, "category": category, "source": "workflow"})
            entry["statuses"] = list(entry["statuses"].values())
        payload = {"kind": "active", "projects": list(projects.values()), "sprints": list(sprints.values()),
                   "tickets": tickets, "comments": comments,
                   # "" only when no field is named for points and the usual one held nothing: the pages then say so
                   "points_field": self._points or (USUAL_POINTS_FIELD if any(t["points"] is not None for t in tickets) else "")}
        bad = problems(payload, SYNC_SCHEMA)
        if bad:
            raise api.ContractError("Jira's answer does not match the sync shape: " + "; ".join(bad[:5]), retryable=False)
        return payload

    def _search(self, jql: str, sprint_field: str = DEFAULT_SPRINT_FIELD) -> list[dict]:
        found: list[dict] = []
        token = ""
        while True:
            wanted = getattr(self, "_points", "") or USUAL_POINTS_FIELD
            query = {"jql": jql, "fields": FIELDS.format(sprint=sprint_field, points=f"{wanted},"),
                     "maxResults": "100"}
            if token:
                query["nextPageToken"] = token
            data = self._request("GET", "/rest/api/3/search/jql?" + urllib.parse.urlencode(query))
            found += data.get("issues") or []
            token = data.get("nextPageToken") or ""
            if not token:
                return found

    def _workflow_statuses(self, project_key: str) -> dict[str, str]:
        """Every status the project's workflows have, with its category. A project that cannot be read adds none."""
        try:
            data = self._request("GET", f"/rest/api/3/project/{urllib.parse.quote(project_key)}/statuses")
        except api.ContractError:
            return {}
        out: dict[str, str] = {}
        for kind in data if isinstance(data, list) else []:
            for s in kind.get("statuses") or []:
                if s.get("name"):
                    out.setdefault(s["name"], _category(s))
        return out

    def board(self, board_id: str) -> dict:
        """A Jira board the account can see: {"id", "name"}. Raises ContractError when it cannot be read."""
        if not str(board_id).isdigit():
            raise api.ContractError(f"bad board id {board_id!r}", retryable=False)
        got = self._request("GET", f"/rest/agile/1.0/board/{int(board_id)}")
        return {"id": str(got.get("id", board_id)), "name": got.get("name") or ""}

    # --- reads and writes the outbox needs -----------------------------------------------------------------

    def observe_items(self, keys: list[str]) -> dict:
        """{key: {"status": name, "transitions": [{"id", "to"}]}} for each key Jira could be read for."""
        out: dict[str, dict] = {}
        for key in keys:
            try:
                status = ((self._request("GET", f"/rest/api/3/issue/{_key(key)}?fields=status").get("fields") or {})
                          .get("status") or {}).get("name", "")
                moves = self._request("GET", f"/rest/api/3/issue/{key}/transitions").get("transitions") or []
            except api.ContractError:
                continue  # one ticket that cannot be read is left out, as the outbox expects
            out[key] = {"status": status, "transitions": [
                {"id": str(t.get("id")), "to": (t.get("to") or {}).get("name", "")} for t in moves]}
        return out

    def send_transitions(self, sends: list[dict]) -> list[dict]:
        """Apply each queued move. One entry per send: id, ok, jira_status, error."""
        results = []
        for s in sends:
            try:
                self._request("POST", f"/rest/api/3/issue/{_key(s['key'])}/transitions",
                              {"transition": {"id": str(s["transition_id"])}})
                status = ((self._request("GET", f"/rest/api/3/issue/{s['key']}?fields=status").get("fields") or {})
                          .get("status") or {}).get("name", "")
                results.append({"id": s["id"], "ok": True, "jira_status": status})
            except api.ContractError as e:
                results.append({"id": s["id"], "ok": False, "jira_status": "", "error": e.message})
        return results

    def link_blocks(self, pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """Create "Blocks" links: the first key blocks the second. Returns the pairs Jira linked."""
        linked = []
        for prerequisite, dependent in pairs:
            self._request("POST", "/rest/api/3/issueLink", {
                "type": {"name": "Blocks"}, "outwardIssue": {"key": _key(prerequisite)},
                "inwardIssue": {"key": _key(dependent)}})
            linked.append((prerequisite, dependent))
        return linked

    def move_to_sprint(self, keys: list[str], sprint_id: str) -> list[str]:
        """Put tickets into a sprint, changing nothing else on them. Returns the keys moved."""
        if not keys:
            raise api.ContractError("no tickets to move", retryable=False)
        self._request("POST", f"/rest/agile/1.0/sprint/{self._id(sprint_id)}/issue",
                      {"issues": [_key(k) for k in keys]})
        return list(keys)


def _category(status: dict) -> str:
    key = (status.get("statusCategory") or {}).get("key")
    return key if key in ("new", "indeterminate", "done") else "indeterminate"


def _link(link: dict) -> dict | None:
    direction, other = ("inward", link.get("inwardIssue")) if link.get("inwardIssue") else ("outward", link.get("outwardIssue"))
    if not other:
        return None
    f = other.get("fields") or {}
    return {"type": (link.get("type") or {}).get("name", ""), "direction": direction, "key": other.get("key", ""),
            "summary": f.get("summary"), "status": (f.get("status") or {}).get("name")}
