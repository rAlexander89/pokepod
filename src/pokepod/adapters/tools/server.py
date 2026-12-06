"""The tool server: an MCP stdio transport that serves granted contract operations to an agent runner.

It knows four things: operation names, their JSON input schemas, their handlers, and the grants. It does not know
the workflow, the stages, or any provider. The composition root builds the operation table from the registry and
passes it in with the grant set; the server exposes only the granted operations and checks every call against the
grants before the handler runs.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, TextIO

from pokepod.plugin_api import ContractError

logger = logging.getLogger(__name__)

PROTOCOL = "2024-11-05"
SERVER_INFO = {"name": "pokepod-tools", "version": "0.1"}

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
NOT_GRANTED = -32001       # the run was not granted this operation, or no provider offers it

Handler = Callable[[dict[str, Any]], Any]

WIRE_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def wire_name(contract_name: str) -> str:
    """The name an agent sees for a contract operation. MCP tool names must match WIRE_NAME, so dots become
    underscores: `item.comment` is `item_comment`. Grants and the catalogue keep the contract name."""
    name = contract_name.replace(".", "_")
    if not WIRE_NAME.match(name):
        raise ValueError(f"operation {contract_name!r} has no valid tool name")
    return name


@dataclass(frozen=True)
class Operation:
    """One contract operation as the server sees it: a name, a description, a JSON input schema, and a handler
    that takes the decoded arguments and returns a JSON-serializable value (or a dataclass from the contract)."""
    name: str
    description: str
    input_schema: Mapping[str, Any]
    handler: Handler


class _RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class ToolServer:
    """Serves the granted operations that have a provider. Anything else is neither listed nor callable."""

    def __init__(self, granted: Iterable[str], operations: Mapping[str, Operation]):
        granted = frozenset(granted)
        # Only a granted operation that has a provider is served. Keyed by the name the agent calls.
        self._by_wire: dict[str, Operation] = {
            wire_name(op.name): op for name, op in operations.items() if name in granted}

    def tools(self) -> list[dict[str, Any]]:
        return [{"name": wire, "description": op.description, "inputSchema": dict(op.input_schema)}
                for wire, op in sorted(self._by_wire.items())]

    def handle(self, message: Any) -> dict[str, Any] | None:
        """Answer one JSON-RPC message. Returns None for notifications, which get no reply."""
        if not isinstance(message, dict):
            return _error(None, INVALID_REQUEST, "invalid request: expected a JSON object")
        if "id" not in message:
            return None  # a notification; nothing to answer
        mid = message.get("id")
        method = message.get("method")
        if not isinstance(method, str):
            return _error(mid, INVALID_REQUEST, "invalid request: no method")
        try:
            params = message.get("params") or {}
            if not isinstance(params, dict):
                raise _RpcError(INVALID_PARAMS, "params must be an object")
            result = self._dispatch(method, params)
        except _RpcError as e:
            return _error(mid, e.code, e.message)
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            return {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": self.tools()}
        if method == "tools/call":
            return self._call(params)
        raise _RpcError(METHOD_NOT_FOUND, f"method not found: {method}")

    def _call(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str):
            raise _RpcError(INVALID_PARAMS, "tools/call needs an operation name")
        # The grant check happens here, at dispatch, before any handler runs: an operation is served only if it
        # was granted and has a provider, and that is the only table a call can reach.
        op = self._by_wire.get(name)
        if op is None:
            raise _RpcError(NOT_GRANTED, f"operation not granted or not available: {name}")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            raise _RpcError(INVALID_PARAMS, f"arguments for {name} must be an object")
        missing = [key for key in op.input_schema.get("required", []) if key not in args]
        if missing:
            raise _RpcError(INVALID_PARAMS, f"{name} is missing: {', '.join(missing)}")
        try:
            value = op.handler(args)
        except ContractError as e:
            return _tool_result(e.message, is_error=True, retryable=e.retryable)
        except Exception:  # never leak a traceback or an internal message to the agent
            logger.exception("operation %s failed", name)
            return _tool_result("internal error: the operation failed", is_error=True, retryable=False)
        return _tool_result(json.dumps(_jsonable(value), default=str), is_error=False, retryable=False)


def serve(server: ToolServer, stdin: TextIO, stdout: TextIO) -> None:
    """Read JSON-RPC messages, one per line, and write one reply per line until the input ends."""
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            reply: dict[str, Any] | None = _error(None, PARSE_ERROR, "parse error: not JSON")
        else:
            reply = server.handle(message)
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()


def _tool_result(text: str, *, is_error: bool, retryable: bool) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error, "retryable": retryable}


def _error(mid: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def _jsonable(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in value]
    return value
