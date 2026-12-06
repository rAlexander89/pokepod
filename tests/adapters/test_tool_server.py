"""The tool server: MCP over stdio, driven through in-memory streams. It serves only granted operations and checks
every call against the grants before the handler runs."""

import io
import json

import pytest

from pokepod import plugin_api as api
from pokepod.adapters.tools import CATALOGUE, ToolServer, build_table, serve
from pokepod.adapters.tools.server import wire_name, INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND, NOT_GRANTED, PARSE_ERROR


def drive(server, *messages):
    """Send each message as one line, return the parsed replies in order."""
    stdin = io.StringIO("".join((m if isinstance(m, str) else json.dumps(m)) + "\n" for m in messages))
    stdout = io.StringIO()
    serve(server, stdin, stdout)
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


def call(name, arguments=None, mid=1):
    return {"jsonrpc": "2.0", "id": mid, "method": "tools/call",
            "params": {"name": wire_name(name), "arguments": arguments or {}}}


def recorder(result=None, raises=None):
    """A handler that records its arguments and returns `result`, or raises `raises`."""
    seen = []

    def handler(args):
        seen.append(args)
        if raises is not None:
            raise raises
        return result

    return handler, seen


REF = {"workflow_id": "default", "key": "WF-1"}


def test_tools_list_returns_exactly_the_granted_operations_with_their_schemas():
    table = build_table({"item.comment": recorder()[0], "item.get": recorder()[0], "change.open": recorder()[0],
                         "workspace.diff": recorder()[0]})
    server = ToolServer(granted={"item.comment", "item.get"}, operations=table)

    (reply,) = drive(server, {"jsonrpc": "2.0", "id": 7, "method": "tools/list"})

    tools = reply["result"]["tools"]
    assert [t["name"] for t in tools] == ["item_comment", "item_get"]
    by_wire = {wire_name(entry.name): entry for entry in CATALOGUE.values()}
    for tool in tools:
        assert tool["inputSchema"] == by_wire[tool["name"]].input_schema
        assert tool["description"] == by_wire[tool["name"]].description


def test_a_granted_operation_without_a_provider_is_not_offered_or_callable():
    table = build_table({"item.comment": recorder()[0]})
    server = ToolServer(granted={"item.comment", "change.open"}, operations=table)

    listed, called = drive(server, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, call("change.open", {}))

    assert [t["name"] for t in listed["result"]["tools"]] == ["item_comment"]
    assert called["error"]["code"] == NOT_GRANTED


def test_a_granted_call_runs_its_handler_with_the_decoded_arguments_and_returns_text():
    handler, seen = recorder(result={"id": "c-9"})
    server = ToolServer({"item.comment"}, build_table({"item.comment": handler}))

    (reply,) = drive(server, call("item.comment", {"ref": REF, "body": "hello"}))

    assert seen == [{"ref": REF, "body": "hello"}]
    assert reply["result"]["isError"] is False
    assert reply["result"]["content"] == [{"type": "text", "text": json.dumps({"id": "c-9"})}]


def test_a_contract_dataclass_result_is_returned_as_json():
    item = api.Item(ref=api.ItemRef("default", "WF-1"), title="Fix it", state="dev", fields={"n": 1})
    handler, _ = recorder(result=item)
    server = ToolServer({"item.get"}, build_table({"item.get": handler}))

    (reply,) = drive(server, call("item.get", {"ref": REF}))

    body = json.loads(reply["result"]["content"][0]["text"])
    assert body == {"ref": {"workflow_id": "default", "key": "WF-1"}, "title": "Fix it", "state": "dev",
                    "fields": {"n": 1}}


def test_a_call_for_an_operation_not_granted_is_refused_and_the_handler_never_runs():
    handler, seen = recorder(result="should not run")
    server = ToolServer(granted={"item.get"}, operations=build_table({"item.comment": handler}))

    (reply,) = drive(server, call("item.comment", {"ref": REF, "body": "x"}))

    assert seen == []
    assert "error" in reply and "result" not in reply
    assert reply["error"]["code"] == NOT_GRANTED
    assert "item_comment" in reply["error"]["message"]


def test_a_granted_name_is_still_checked_against_the_grants_when_called():
    handler, seen = recorder(result="x")
    server = ToolServer(granted=set(), operations=build_table({"item.comment": handler}))

    (reply,) = drive(server, call("item.comment", {"ref": REF, "body": "x"}))

    assert seen == [] and reply["error"]["code"] == NOT_GRANTED


def test_a_contract_error_returns_a_tool_error_with_its_message_and_retryable_flag():
    handler, _ = recorder(raises=api.ContractError("no item WF-1 in workflow default", retryable=True))
    server = ToolServer({"item.get"}, build_table({"item.get": handler}))

    (reply,) = drive(server, call("item.get", {"ref": REF}))

    result = reply["result"]
    assert result["isError"] is True
    assert result["content"] == [{"type": "text", "text": "no item WF-1 in workflow default"}]
    assert result["retryable"] is True


def test_an_unexpected_exception_returns_a_generic_error_without_the_traceback():
    handler, _ = recorder(raises=RuntimeError("db password is hunter2 at /srv/secret.py"))
    server = ToolServer({"item.get"}, build_table({"item.get": handler}))

    (reply,) = drive(server, call("item.get", {"ref": REF}))

    result = reply["result"]
    text = result["content"][0]["text"]
    assert result["isError"] is True
    assert text == "internal error: the operation failed"
    assert "hunter2" not in json.dumps(reply)
    assert "Traceback" not in json.dumps(reply)
    assert result["retryable"] is False


def test_a_call_missing_a_required_argument_is_refused_before_the_handler_runs():
    handler, seen = recorder(result="x")
    server = ToolServer({"item.comment"}, build_table({"item.comment": handler}))

    (reply,) = drive(server, call("item.comment", {"ref": REF}))

    assert seen == []
    assert reply["error"]["code"] == INVALID_PARAMS
    assert "body" in reply["error"]["message"]


def test_malformed_json_returns_a_parse_error():
    server = ToolServer({"item.get"}, build_table({"item.get": recorder()[0]}))

    (reply,) = drive(server, "{not json")

    assert reply["id"] is None
    assert reply["error"]["code"] == PARSE_ERROR


def test_a_non_object_message_returns_an_invalid_request():
    server = ToolServer({"item.get"}, build_table({"item.get": recorder()[0]}))

    (reply,) = drive(server, [1, 2, 3])

    assert reply["error"]["code"] == INVALID_REQUEST


def test_an_unknown_method_returns_method_not_found():
    server = ToolServer({"item.get"}, build_table({"item.get": recorder()[0]}))

    (reply,) = drive(server, {"jsonrpc": "2.0", "id": 3, "method": "resources/list"})

    assert reply["id"] == 3
    assert reply["error"]["code"] == METHOD_NOT_FOUND


def test_initialize_ping_and_notifications_follow_the_protocol():
    server = ToolServer({"item.get"}, build_table({"item.get": recorder()[0]}))

    init, ping, *rest = drive(
        server,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
    )

    assert init["result"]["protocolVersion"] == "2024-11-05"
    assert init["result"]["capabilities"] == {"tools": {}}
    assert ping == {"jsonrpc": "2.0", "id": 2, "result": {}}
    assert rest == []


def test_blank_lines_are_skipped():
    server = ToolServer(set(), {})

    replies = drive(server, "", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, "   ")

    assert replies == [{"jsonrpc": "2.0", "id": 1, "result": {}}]


def test_a_tools_call_without_a_name_is_invalid_params():
    server = ToolServer({"item.get"}, build_table({"item.get": recorder()[0]}))

    (reply,) = drive(server, {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {}})

    assert reply["error"]["code"] == INVALID_PARAMS


def test_the_catalogue_maps_every_operation_to_a_real_port_method():
    ports = {"ItemSource": api.ItemSource, "SourceControl": api.SourceControl, "Workspace": api.Workspace}
    for spec in CATALOGUE.values():
        port, method = spec.contract.split(".")
        assert hasattr(ports[port], method), spec.contract

    assert {spec.contract for spec in CATALOGUE.values()} == {
        "ItemSource.list_items", "ItemSource.get_item", "ItemSource.set_state", "ItemSource.comment",
        "ItemSource.link", "SourceControl.open_change", "SourceControl.change_status", "SourceControl.merge",
        "SourceControl.runs", "Workspace.prepare", "Workspace.head", "Workspace.diff", "Workspace.push",
    }


def test_build_table_refuses_a_name_that_is_not_a_contract_operation():
    with pytest.raises(ValueError, match="item.commnet"):
        build_table({"item.commnet": recorder()[0]})


def test_every_catalogue_name_is_a_valid_tool_name_for_mcp():
    import re
    from pokepod.adapters.tools.server import WIRE_NAME
    for spec in CATALOGUE.values():
        assert WIRE_NAME.match(wire_name(spec.name)), spec.name
        assert "." not in wire_name(spec.name)
