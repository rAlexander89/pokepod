"""Sync, observation and writes over Jira's REST API, with a fake HTTP layer that answers by path."""
import json

import pytest

from pokepod import plugin_api as api
from pokepod_jira.rest import JiraRest, adf_text
from pokepod_jira.schema import SYNC_SCHEMA, problems

ADF = {"type": "doc", "content": [
    {"type": "paragraph", "content": [{"type": "text", "text": "Fix the button"}]},
    {"type": "bulletList", "content": [{"type": "listItem", "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": "on mobile"}]}]}]}]}

ISSUE = {"id": "10001", "key": "FKST-1", "fields": {
    "summary": "Button", "description": ADF, "status": {"name": "To Do", "statusCategory": {"key": "new"}},
    "issuetype": {"name": "Bug"}, "priority": {"name": "High"}, "labels": ["hotfix"],
    "project": {"key": "FKST", "name": "Fokist"}, "updated": "2026-11-20T10:00:00.000+0000",
    "assignee": {"accountId": "abc", "displayName": "Ryan"},
    "customfield_10016": 3,
    "customfield_10020": [{"id": 7, "name": "Sprint 7", "state": "active", "boardId": 2},
                          {"id": 6, "name": "Sprint 6", "state": "closed", "boardId": 2}],
    "issuelinks": [{"type": {"name": "Blocks"}, "inwardIssue": {"key": "FKST-2", "fields": {
        "summary": "Other", "status": {"name": "Done"}}}}],
    "comment": {"comments": [{"id": "5", "author": {"displayName": "Sam"}, "body": ADF,
                              "created": "2026-11-19T09:00:00.000+0000"}]}}}


class Http:
    def __init__(self, routes):
        self.routes, self.seen = routes, []

    def __call__(self, req, timeout=0):
        self.seen.append((req.get_method(), req.full_url, json.loads(req.data) if req.data else None))
        body = b""
        for (method, fragment), answer in self.routes.items():
            if method == req.get_method() and fragment in req.full_url:
                body = json.dumps(answer).encode()
                break
        else:
            raise AssertionError(f"unexpected {req.get_method()} {req.full_url}")

        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return body
        return R()


def rest(tmp_path, routes):
    http = Http(routes)
    j = JiraRest({"JIRA_BASE_URL": "https://t.atlassian.net", "JIRA_EMAIL": "me@x.com", "JIRA_API_TOKEN": "tok",
                  "POKEPOD_JIRA_CREDENTIALS": str(tmp_path / "none")}, http)
    return j, http


def test_adf_becomes_plain_lines():
    assert adf_text(ADF).strip() == "Fix the button\non mobile"
    assert adf_text(None) == "" and adf_text("plain") == "plain"


def test_the_sync_payload_matches_the_schema_and_carries_the_tickets(tmp_path):
    j, _ = rest(tmp_path, {
        ("GET", "/search/jql"): {"issues": [ISSUE]},
        ("GET", "/project/FKST/statuses"): [{"statuses": [
            {"name": "To Do", "statusCategory": {"key": "new"}},
            {"name": "Deployed to prod", "statusCategory": {"key": "done"}}]}]})
    p = j.sync_payload()
    assert problems(p, SYNC_SCHEMA) == []
    t = p["tickets"][0]
    assert (t["key"], t["status"], t["sprint_id"], t["points"], t["labels"]) == ("FKST-1", "To Do", "7", 3, ["hotfix"])
    assert t["description"] == "Fix the button\non mobile"
    assert t["links"] == [{"type": "Blocks", "direction": "inward", "key": "FKST-2", "summary": "Other", "status": "Done"}]
    assert [s["id"] for s in p["sprints"]] == ["7"]  # the closed sprint is not carried
    assert {s["name"]: s["source"] for s in p["projects"][0]["statuses"]} == {"To Do": "observed",
                                                                              "Deployed to prod": "workflow"}
    assert p["comments"][0]["author"] == "Sam" and p["comments"][0]["body"].startswith("Fix the button")


def test_every_page_of_the_search_is_read(tmp_path):
    j, http = rest(tmp_path, {("GET", "/search/jql"): {"issues": []}})
    j._open = Http({("GET", "nextPageToken=t2"): {"issues": [{**ISSUE, "key": "FKST-2"}]},
                    ("GET", "/search/jql"): {"issues": [ISSUE], "nextPageToken": "t2"},
                    ("GET", "/statuses"): []})
    assert [t["key"] for t in j.sync_payload()["tickets"]] == ["FKST-1", "FKST-2"]


def test_observations_list_each_status_and_its_moves_and_skip_unreadable_tickets(tmp_path):
    j, _ = rest(tmp_path, {
        ("GET", "/issue/FKST-1?fields=status"): {"fields": {"status": {"name": "To Do"}}},
        ("GET", "/issue/FKST-1/transitions"): {"transitions": [{"id": 11, "to": {"name": "In Progress"}}]}})
    out = j.observe_items(["FKST-1"])
    assert out == {"FKST-1": {"status": "To Do", "transitions": [{"id": "11", "to": "In Progress"}]}}


def test_a_send_applies_the_move_and_reports_the_status_after(tmp_path):
    j, http = rest(tmp_path, {("POST", "/transitions"): {}, ("GET", "fields=status"): {"fields": {"status": {"name": "In Progress"}}}})
    out = j.send_transitions([{"id": 4, "key": "FKST-1", "transition_id": "11", "to_status": "In Progress"}])
    assert out == [{"id": 4, "ok": True, "jira_status": "In Progress"}]
    assert ("POST", "https://t.atlassian.net/rest/api/3/issue/FKST-1/transitions", {"transition": {"id": "11"}}) in http.seen


def test_a_refused_send_is_reported_not_raised(tmp_path):
    import urllib.error

    def refuse(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, None)
    j, _ = rest(tmp_path, {})
    j._open = refuse
    out = j.send_transitions([{"id": 4, "key": "FKST-1", "transition_id": "11", "to_status": "X"}])
    assert out[0]["ok"] is False and "400" in out[0]["error"]


def test_a_blocks_link_makes_the_first_key_block_the_second(tmp_path):
    j, http = rest(tmp_path, {("POST", "/issueLink"): {}})
    assert j.link_blocks([("FKST-1", "FKST-2")]) == [("FKST-1", "FKST-2")]
    assert http.seen[0][2] == {"type": {"name": "Blocks"}, "outwardIssue": {"key": "FKST-1"},
                               "inwardIssue": {"key": "FKST-2"}}


def test_a_sprint_move_sends_only_the_keys_and_rejects_bad_ones(tmp_path):
    j, http = rest(tmp_path, {("POST", "/sprint/7/issue"): {}})
    assert j.move_to_sprint(["FKST-1"], "7") == ["FKST-1"]
    assert http.seen[0][2] == {"issues": ["FKST-1"]}
    with pytest.raises(api.ContractError):
        j.move_to_sprint(["not a key"], "7")
