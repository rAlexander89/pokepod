"""The model's answer is untrusted: it is parsed, checked against the schema, and refused or rejected with a clear
message. Retryable is False for a refusal and a missing connector, True for a malformed or unfinished answer."""

import json

import pytest

from pokepod import plugin_api as api
from pokepod_jira.answer import parse_json, read_answer
from pokepod_jira.connector import CONNECTOR_MESSAGE

GOOD = {
    "kind": "active",
    "projects": [{"key": "PROJ", "name": "Project", "statuses": [
        {"name": "To Do", "category": "new", "source": "observed"}]}],
    "sprints": [{"id": 7, "board_id": 3, "name": "Sprint 7", "state": "active", "goal": None,
                 "start_date": 1700000000, "end_date": 1700600000, "complete_date": None}],
    "tickets": [{"key": "PROJ-1", "project_key": "PROJ", "jira_id": "10001", "summary": "Widget",
                 "status": "To Do", "status_category": "new", "labels": [], "sprint_id": 7, "updated": 1700000100,
                 "links": [{"type": "Blocks", "direction": "inward", "key": "PROJ-2"}]}],
    "comments": [{"ticket_key": "PROJ-1", "jira_comment_id": "500", "author": "Ann", "body": "hi", "created": 1700000200}],
}


def done(output, status="completed", exit_code=0, output_path=None):
    return api.AgentRunResult(status=status, output=output, exit_code=exit_code, output_path=output_path)


def test_a_good_answer_is_returned_as_the_payload():
    assert read_answer(done(json.dumps(GOOD))) == GOOD


def test_a_fenced_answer_is_accepted():
    assert read_answer(done("Here it is:\n```json\n" + json.dumps(GOOD) + "\n```")) == GOOD


def test_prose_around_the_json_is_tolerated():
    assert read_answer(done("Done. " + json.dumps(GOOD) + " Thanks.")) == GOOD


def test_a_malformed_answer_is_retryable():
    with pytest.raises(api.ContractError) as info:
        read_answer(done("this is not json at all"))
    assert info.value.retryable is True
    assert "not JSON" in info.value.message


def test_an_answer_that_breaks_the_schema_is_retryable_and_names_the_path():
    broken = dict(GOOD, tickets=[{"key": "PROJ-1"}])  # missing the required fields
    with pytest.raises(api.ContractError) as info:
        read_answer(done(json.dumps(broken)))
    assert info.value.retryable is True
    assert "$.tickets[0]" in info.value.message and "'summary'" in info.value.message


def test_a_wrong_kind_is_rejected_by_the_schema():
    with pytest.raises(api.ContractError, match="kind"):
        read_answer(done(json.dumps(dict(GOOD, kind="backlog"))))


def test_a_boolean_is_not_an_integer_timestamp():
    bad = json.loads(json.dumps(GOOD))
    bad["tickets"][0]["updated"] = True
    with pytest.raises(api.ContractError, match=r"\$\.tickets\[0\]\.updated"):
        read_answer(done(json.dumps(bad)))


def test_a_clear_refusal_is_not_retryable_and_says_why():
    with pytest.raises(api.ContractError) as info:
        read_answer(done('{"refused": "Jira rejected the search: the site is read-only"}'))
    assert info.value.retryable is False
    assert info.value.message == "Jira refused the read: Jira rejected the search: the site is read-only"


def test_a_refusal_with_extra_keys_is_not_taken_as_a_refusal():
    with pytest.raises(api.ContractError) as info:
        read_answer(done('{"refused": "no", "kind": "active"}'))
    assert info.value.retryable is True  # it is simply the wrong shape


def test_a_run_that_did_not_finish_is_retryable():
    with pytest.raises(api.ContractError) as info:
        read_answer(done("", status="timed_out", exit_code=None))
    assert info.value.retryable is True
    assert "timed_out" in info.value.message


def test_the_connector_missing_is_reported_with_the_fixed_message(tmp_path):
    saved = tmp_path / "output.jsonl"
    saved.write_text('{"type":"tool_result","content":"No such tool available: mcp__atlassian__getJiraIssue"}\n')
    with pytest.raises(api.ContractError) as info:
        read_answer(done("", status="failed", exit_code=1, output_path=str(saved)))
    assert info.value.message == CONNECTOR_MESSAGE
    assert info.value.retryable is False


def test_the_connector_missing_is_seen_in_a_plain_answer_too():
    text = "I don't have access to the Atlassian tools in this session."
    with pytest.raises(api.ContractError) as info:
        read_answer(done(text))
    assert info.value.message == CONNECTOR_MESSAGE
    assert info.value.retryable is False


def test_a_refusal_about_the_connector_gives_the_connector_message():
    with pytest.raises(api.ContractError) as info:
        read_answer(done('{"refused": "The Atlassian tools are not available to me"}'))
    assert info.value.message == CONNECTOR_MESSAGE


def test_parse_json_reads_a_bare_value():
    assert parse_json('{"a": 1}') == {"a": 1}
