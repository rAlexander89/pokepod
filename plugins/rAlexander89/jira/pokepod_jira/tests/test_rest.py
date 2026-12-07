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


FIELDS_ROUTE = ("GET", "/rest/api/3/field")
SPRINT_FIELD = [{"id": "customfield_10020", "name": "Sprint", "schema": {"custom": "com.pyxis.greenhopper.jira:gh-sprint"}}]


def rest(tmp_path, routes):
    http = Http({FIELDS_ROUTE: SPRINT_FIELD, **routes})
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
    j._open = Http({FIELDS_ROUTE: SPRINT_FIELD, ("GET", "nextPageToken=t2"): {"issues": [{**ISSUE, "key": "FKST-2"}]},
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


# --- the Sprint field is found by name, not assumed ---------------------------------------------------------

def on_another_site(issue, field_id="customfield_10115"):
    """The same issue as a site whose Sprint field has a different id."""
    f = dict(issue["fields"])
    f[field_id] = f.pop("customfield_10020")
    return {**issue, "fields": f}


def test_a_site_whose_sprint_field_has_another_id_still_gets_its_sprints(tmp_path):
    j, http = rest(tmp_path, {
        FIELDS_ROUTE: [{"id": "customfield_10115", "name": "Sprint", "schema": {"custom": "com.pyxis.greenhopper.jira:gh-sprint"}}],
        ("GET", "/search/jql"): {"issues": [on_another_site(ISSUE)]}, ("GET", "/statuses"): []})
    p = j.sync_payload()
    assert p["tickets"][0]["sprint_id"] == "7" and [s["id"] for s in p["sprints"]] == ["7"]
    searched = [url for _, url, _ in http.seen if "/search/jql" in url][0]
    assert "customfield_10115" in searched and "customfield_10020" not in searched


def test_the_field_is_asked_for_once_and_remembered(tmp_path):
    j, http = rest(tmp_path, {("GET", "/search/jql"): {"issues": []}})
    j.sync_payload()
    j.sync_payload()
    assert len([1 for _, url, _ in http.seen if url.endswith("/rest/api/3/field")]) == 1


def test_a_site_with_no_sprint_field_falls_back_to_the_usual_id(tmp_path):
    j, http = rest(tmp_path, {FIELDS_ROUTE: [{"id": "summary", "name": "Summary"}],
                              ("GET", "/search/jql"): {"issues": [ISSUE]}, ("GET", "/statuses"): []})
    assert j.sync_payload()["tickets"][0]["sprint_id"] == "7"
    assert "customfield_10020" in [url for _, url, _ in http.seen if "/search/jql" in url][0]


def test_when_two_fields_are_named_sprint_the_one_of_the_sprint_type_wins(tmp_path):
    j, _ = rest(tmp_path, {FIELDS_ROUTE: [
        {"id": "customfield_10001", "name": "Sprint", "schema": {"custom": "something-else"}},
        {"id": "customfield_10115", "name": "Sprint", "schema": {"custom": "com.pyxis.greenhopper.jira:gh-sprint"}}]})
    assert j._sprint_field() == "customfield_10115"


def test_a_field_list_that_cannot_be_read_falls_back_and_asks_again_next_time(tmp_path):
    j, _ = rest(tmp_path, {})
    j._request = lambda *a, **k: (_ for _ in ()).throw(api.ContractError("HTTP 403", retryable=False))
    assert j._sprint_field() == "customfield_10020" and not getattr(j, "_sprint_field_id", None)


# --- linked boards scope the sync -------------------------------------------------------------------------------

def issue_in(key, *sprints):
    return {**ISSUE, "id": key[-1] + "000", "key": key, "fields": {**ISSUE["fields"], "customfield_10020": list(sprints)}}


S_A = {"id": 7, "name": "Sprint A", "state": "active", "boardId": 2}
S_B = {"id": 9, "name": "Sprint B", "state": "active", "boardId": 5}
S_OLD = {"id": 3, "name": "Old", "state": "closed", "boardId": 2}


def scoped(tmp_path, boards):
    j, _ = rest(tmp_path, {("GET", "/search/jql"): {"issues": [
        issue_in("FKST-1", S_A), issue_in("FKST-2", S_B), issue_in("FKST-3", S_A, S_B),
        issue_in("FKST-4"), issue_in("FKST-5", S_OLD)]}, ("GET", "/statuses"): []})
    return j.sync_payload(boards)


def test_with_no_board_linked_every_open_sprint_is_read(tmp_path):
    p = scoped(tmp_path, ())
    assert [t["key"] for t in p["tickets"]] == ["FKST-1", "FKST-2", "FKST-3", "FKST-4", "FKST-5"]
    assert sorted(s["id"] for s in p["sprints"]) == ["7", "9"]


def test_a_linked_board_keeps_only_its_sprints_and_drops_tickets_that_are_only_elsewhere(tmp_path):
    p = scoped(tmp_path, ["2"])
    keys = {t["key"]: t["sprint_id"] for t in p["tickets"]}
    assert keys == {"FKST-1": "7", "FKST-3": "7", "FKST-4": None, "FKST-5": None}  # FKST-2 is only on board 5
    assert [s["id"] for s in p["sprints"]] == ["7"]


def test_a_ticket_on_two_boards_takes_the_sprint_on_the_board_that_is_linked(tmp_path):
    p = scoped(tmp_path, ["5"])
    assert {t["key"]: t["sprint_id"] for t in p["tickets"]}["FKST-3"] == "9"


def test_boards_may_be_given_as_numbers_or_text(tmp_path):
    assert [t["key"] for t in scoped(tmp_path, [5])["tickets"]][:2] == ["FKST-2", "FKST-3"]


# --- a board the account can see ----------------------------------------------------------------------------------

def test_a_board_is_read_for_its_name(tmp_path):
    j, http = rest(tmp_path, {("GET", "/rest/agile/1.0/board/12"): {"id": 12, "name": "Platform board", "type": "scrum"}})
    assert j.board("12") == {"id": "12", "name": "Platform board"}


def test_a_board_the_account_cannot_see_is_refused(tmp_path):
    from urllib.error import HTTPError

    def deny(req, timeout=0):
        raise HTTPError(req.full_url, 404, "Not Found", {}, None)
    j = JiraRest({"JIRA_BASE_URL": "https://t.atlassian.net", "JIRA_EMAIL": "me@x.com", "JIRA_API_TOKEN": "tok",
                  "POKEPOD_JIRA_CREDENTIALS": str(tmp_path / "none")}, deny)
    with pytest.raises(api.ContractError, match="404"):
        j.board("99")
    with pytest.raises(api.ContractError, match="bad board id"):
        j.board("1; drop")
