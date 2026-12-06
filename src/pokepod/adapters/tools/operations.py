"""The operation catalogue: each contract operation the tool server can serve, with its JSON input schema.

Names follow the contract: `item.comment` is ItemSource.comment, `change.open` is SourceControl.open_change. A
handler is supplied by the composition root for each provider that is present; an operation with no provider is
simply not offered. ModelRunner.complete is not an operation: the model is not a tool.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .server import Handler, Operation

_STR = {"type": "string"}
_REF = {
    "type": "object",
    "properties": {"workflow_id": _STR, "key": _STR},
    "required": ["workflow_id", "key"],
    "additionalProperties": False,
}
_CHANGE = {
    "type": "object",
    "properties": {"repo": _STR, "ref": _STR, "url": {"type": ["string", "null"]}},
    "required": ["repo", "ref"],
    "additionalProperties": False,
}


def _schema(properties: Mapping[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": dict(properties), "required": list(required or properties),
            "additionalProperties": False}


@dataclass(frozen=True)
class OperationSpec:
    name: str                       # the operation name a grant refers to, e.g. "item.comment"
    contract: str                   # the port method it maps to, e.g. "ItemSource.comment"
    description: str
    input_schema: Mapping[str, Any]


CATALOGUE: Mapping[str, OperationSpec] = {spec.name: spec for spec in (
    OperationSpec("item.list", "ItemSource.list_items", "List the items of a workflow.",
                  _schema({"workflow_id": _STR, "query": {"type": "object"}}, ["workflow_id"])),
    OperationSpec("item.get", "ItemSource.get_item", "Get one item by its reference.",
                  _schema({"ref": _REF})),
    OperationSpec("item.set_state", "ItemSource.set_state", "Set an item's state.",
                  _schema({"ref": _REF, "state": _STR})),
    OperationSpec("item.comment", "ItemSource.comment", "Add a comment to an item. Returns the comment's id.",
                  _schema({"ref": _REF, "body": _STR})),
    OperationSpec("item.link", "ItemSource.link", "Say that a dependent item waits for a blocker.",
                  _schema({"blocker": _REF, "dependent": _REF})),
    OperationSpec("change.open", "SourceControl.open_change", "Open a change (pull request) in a repository.",
                  _schema({"repo": _STR, "head": _STR, "base": _STR, "title": _STR, "body": _STR})),
    OperationSpec("change.status", "SourceControl.change_status", "Get a change's state, approval and checks.",
                  _schema({"change": _CHANGE})),
    OperationSpec("change.merge", "SourceControl.merge", "Merge a change. Returns whether it merged.",
                  _schema({"change": _CHANGE})),
    OperationSpec("change.runs", "SourceControl.runs", "List the automated runs on a repository ref.",
                  _schema({"repo": _STR, "ref": _STR})),
    OperationSpec("workspace.prepare", "Workspace.prepare", "Prepare an item's checkout; returns its path.",
                  _schema({"ref": _REF})),
    OperationSpec("workspace.head", "Workspace.head", "Get the commit at the head of an item's checkout.",
                  _schema({"ref": _REF})),
    OperationSpec("workspace.diff", "Workspace.diff", "Get the diff of an item's checkout.",
                  _schema({"ref": _REF})),
    OperationSpec("workspace.push", "Workspace.push", "Push an item's checkout. Returns whether it reached the remote.",
                  _schema({"ref": _REF})),
)}


def build_table(handlers: Mapping[str, Handler]) -> dict[str, Operation]:
    """The operation table the tool server takes: one Operation per supplied handler. Raises if a name is not a
    contract operation, so a typo in the composition root fails at startup rather than as a missing tool."""
    unknown = sorted(set(handlers) - set(CATALOGUE))
    if unknown:
        raise ValueError(f"not contract operations: {', '.join(unknown)}")
    return {name: Operation(name, CATALOGUE[name].description, CATALOGUE[name].input_schema, handler)
            for name, handler in handlers.items()}
