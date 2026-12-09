"""The shape of the sync answer the plugin asks Claude Code for, and a small validator for it.

The schema is written into the prompt, so the model sees the same shape the plugin checks. The validator reads the
subset of JSON Schema used here (type, enum, required, properties, items) and needs nothing outside the standard
library. An answer that does not match is never applied to the board.
"""

from __future__ import annotations

from typing import Any

_STR = {"type": "string"}
_OPT_STR = {"type": ["string", "null"]}
_ID = {"type": ["string", "integer"]}          # Jira ids arrive as strings or numbers
_OPT_ID = {"type": ["string", "integer", "null"]}
_TS = {"type": ["integer", "null"]}            # unix seconds
_STRINGS = {"type": "array", "items": _STR}

SYNC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["kind", "projects", "sprints", "tickets", "comments"],
    "properties": {
        "points_field": {"type": "string"},
        "kind": {"enum": ["active"]},
        "projects": {"type": "array", "items": {
            "type": "object", "required": ["key", "name", "statuses"],
            "properties": {
                "key": _STR, "name": _STR,
                "statuses": {"type": "array", "items": {
                    "type": "object", "required": ["name", "category"],
                    "properties": {"name": _STR, "category": {"enum": ["new", "indeterminate", "done"]},
                                   "source": {"enum": ["observed", "workflow"]}}}},
            }}},
        "sprints": {"type": "array", "items": {
            "type": "object", "required": ["id", "board_id", "name", "state"],
            "properties": {"id": _ID, "board_id": _ID, "name": _STR, "state": _STR, "goal": _OPT_STR,
                           "start_date": _TS, "end_date": _TS, "complete_date": _TS}}},
        "tickets": {"type": "array", "items": {
            "type": "object", "required": ["key", "project_key", "jira_id", "summary", "status"],
            "properties": {
                "key": _STR, "project_key": _STR, "jira_id": _ID, "summary": _STR,
                "description": _OPT_STR, "acceptance": _OPT_STR, "issue_type": _OPT_STR, "priority": _OPT_STR,
                "points": {"type": ["number", "null"]}, "assignee_id": _OPT_ID, "assignee_name": _OPT_STR,
                "status": _STR, "status_category": _OPT_STR, "labels": _STRINGS, "sprint_id": _OPT_ID,
                "updated": _TS,
                "links": {"type": "array", "items": {
                    "type": "object", "required": ["type", "direction", "key"],
                    "properties": {"type": _STR, "direction": {"enum": ["inward", "outward"]}, "key": _STR,
                                   "summary": _OPT_STR, "status": _OPT_STR}}},
            }}},
        "comments": {"type": "array", "items": {
            "type": "object", "required": ["ticket_key", "jira_comment_id", "body", "created"],
            "properties": {"ticket_key": _STR, "jira_comment_id": _ID, "author": _OPT_STR, "body": _STR,
                           "created": {"type": "integer"}, "updated": _TS}}},
    },
}


def _is(value: Any, type_name: str) -> bool:
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "null":
        return value is None
    if type_name == "array":
        return isinstance(value, list)
    if type_name == "object":
        return isinstance(value, dict)
    raise ValueError(f"the schema uses an unknown type {type_name!r}")


def problems(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Every way `value` breaks `schema`, as short messages naming the path. Empty when it matches."""
    if "type" in schema:
        names = [schema["type"]] if isinstance(schema["type"], str) else list(schema["type"])
        if not any(_is(value, n) for n in names):
            return [f"{path} should be {' or '.join(names)}"]
    found: list[str] = []
    if "enum" in schema and value not in schema["enum"]:
        found.append(f"{path} must be one of {', '.join(map(str, schema['enum']))}")
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                found.append(f"{path} is missing {name!r}")
        for name, sub in schema.get("properties", {}).items():
            if name in value:
                found += problems(value[name], sub, f"{path}.{name}")
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            found += problems(item, schema["items"], f"{path}[{i}]")
    return found
