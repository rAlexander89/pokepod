"""Sprints through Jira's REST API, and the credentials the user is asked for."""
import json
import os
import stat
import urllib.error

import pytest

from pokepod import plugin_api as api
from pokepod_jira.sprints import JiraSprints

TOKEN = "s3cret-token-value"


class Opener:
    def __init__(self, body=b"{}", error=None):
        self.seen, self.body, self.error = [], body, error

    def __call__(self, req, timeout=0):
        self.seen.append((req.get_method(), req.full_url, req.data, dict(req.header_items())))
        if self.error:
            raise self.error
        opener = self

        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return opener.body
        return R()


def env(tmp_path, **extra):
    return {"POKEPOD_JIRA_CREDENTIALS": str(tmp_path / "jira.env"), **extra}


def connected(tmp_path, opener=None):
    j = JiraSprints(env(tmp_path), opener or Opener())
    j.save_credentials("https://team.atlassian.net/", "me@x.com", TOKEN)
    return j


def test_it_is_not_configured_until_the_user_has_entered_credentials(tmp_path):
    assert not JiraSprints(env(tmp_path)).configured()
    assert connected(tmp_path).configured()


def test_the_credentials_are_checked_with_jira_before_they_are_kept(tmp_path):
    http = urllib.error.HTTPError("u", 401, "no", {}, None)
    j = JiraSprints(env(tmp_path), Opener(error=http))
    with pytest.raises(api.ContractError, match="refused"):
        j.save_credentials("https://team.atlassian.net", "me@x.com", TOKEN)
    assert not (tmp_path / "jira.env").exists() and not j.configured()


def test_the_credentials_file_is_owner_only_and_nothing_else_is_written(tmp_path):
    connected(tmp_path)
    path = tmp_path / "jira.env"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert path.read_text() == f"JIRA_BASE_URL=https://team.atlassian.net\nJIRA_EMAIL=me@x.com\nJIRA_API_TOKEN={TOKEN}\n"
    assert not list(tmp_path.glob("*.tmp"))


def test_an_address_that_is_not_https_or_empty_fields_are_refused_without_calling_jira(tmp_path):
    opener = Opener()
    j = JiraSprints(env(tmp_path), opener)
    for site, email, token in [("http://team.atlassian.net", "a@b.c", "t"), ("team.atlassian.net", "a@b.c", "t"),
                               ("https://team.atlassian.net", "", "t"), ("https://team.atlassian.net", "a@b.c", " ")]:
        with pytest.raises(api.ContractError):
            j.save_credentials(site, email, token)
    assert opener.seen == []


def test_the_token_is_never_in_an_error_message(tmp_path):
    j = connected(tmp_path, Opener())
    j._open = Opener(error=urllib.error.HTTPError("u", 403, "no", {}, None))
    with pytest.raises(api.ContractError) as e:
        j.complete_sprint("5")
    assert TOKEN not in str(e.value) and "me@x.com" not in str(e.value)


def test_environment_variables_take_precedence_over_the_file(tmp_path):
    connected(tmp_path)
    seen = Opener()
    j = JiraSprints(env(tmp_path, JIRA_BASE_URL="https://other.atlassian.net", JIRA_EMAIL="o@x.com", JIRA_API_TOKEN="t2"), seen)
    j.complete_sprint("5")
    assert seen.seen[0][1].startswith("https://other.atlassian.net/")


def test_complete_sprint_posts_the_closed_state_with_basic_auth(tmp_path):
    opener = Opener(b"")
    connected(tmp_path, opener)._open = opener
    opener.seen.clear()
    j = JiraSprints(env(tmp_path), opener)
    j.complete_sprint("12")
    method, url, data, headers = opener.seen[0]
    assert (method, url) == ("POST", "https://team.atlassian.net/rest/agile/1.0/sprint/12")
    assert json.loads(data) == {"state": "closed"}
    assert headers["Authorization"].startswith("Basic ")


def test_create_sprint_posts_the_name_and_board_and_returns_the_new_sprint(tmp_path):
    body = json.dumps({"id": 13, "name": "Sprint 3", "state": "future", "originBoardId": 7}).encode()
    opener = Opener(body)
    j = connected(tmp_path, opener)
    opener.seen.clear()
    made = j.create_sprint("Sprint 3", "7")
    method, url, data, _ = opener.seen[0]
    assert (method, url) == ("POST", "https://team.atlassian.net/rest/agile/1.0/sprint")
    assert json.loads(data) == {"name": "Sprint 3", "originBoardId": 7}
    assert (made["id"], made["name"], made["state"], made["board_id"]) == ("13", "Sprint 3", "future", "7")


def test_get_sprint_converts_jiras_dates_to_unix_seconds(tmp_path):
    body = json.dumps({"id": 12, "state": "closed", "name": "S", "originBoardId": 7,
                       "startDate": "2026-11-02T09:00:00.000Z", "completeDate": "2026-11-16T09:00:00.000Z"}).encode()
    got = connected(tmp_path, Opener(body)).get_sprint("12")
    assert got["complete_date"] - got["start_date"] == 14 * 86400 and got["end_date"] is None


def test_a_sprint_or_board_id_that_is_not_a_number_is_refused_before_any_request(tmp_path):
    opener = Opener()
    j = connected(tmp_path, opener)
    opener.seen.clear()
    for call in (lambda: j.complete_sprint("12/../x"), lambda: j.get_sprint("x"), lambda: j.create_sprint("S", "x"),
                 lambda: j.create_sprint(" ", "7")):
        with pytest.raises(api.ContractError):
            call()
    assert opener.seen == []


def test_without_credentials_every_call_says_to_connect_jira(tmp_path):
    with pytest.raises(api.ContractError, match="not connected"):
        JiraSprints(env(tmp_path), Opener()).complete_sprint("5")


# --- the Settings box -------------------------------------------------------------------------------------------

def test_the_box_shows_the_saved_site_and_email_but_never_the_token(tmp_path):
    j = connected(tmp_path)
    assert j.public_values() == {"site": "https://team.atlassian.net", "email": "me@x.com", "only_mine": "yes", "points_field": ""}
    assert TOKEN not in j.status() and TOKEN not in json.dumps(j.public_values())
    assert j.status() == "Connected as me@x.com at https://team.atlassian.net."
    assert JiraSprints(env(tmp_path)).__class__ and JiraSprints({"POKEPOD_JIRA_CREDENTIALS": str(tmp_path / "none.env")}).status() == "Not connected."


def test_saving_with_the_token_left_blank_keeps_the_saved_token(tmp_path):
    opener = Opener()
    j = connected(tmp_path, opener)
    j.update({"site": "https://team.atlassian.net", "email": "new@x.com", "token": ""})
    assert (tmp_path / "jira.env").read_text() == f"JIRA_BASE_URL=https://team.atlassian.net\nJIRA_EMAIL=new@x.com\nJIRA_API_TOKEN={TOKEN}\n"


def test_saving_with_a_new_token_replaces_it_and_a_blank_token_with_nothing_saved_is_refused(tmp_path):
    j = connected(tmp_path)
    j.update({"site": "https://team.atlassian.net", "email": "me@x.com", "token": "another-token"})
    assert "another-token" in (tmp_path / "jira.env").read_text() and TOKEN not in (tmp_path / "jira.env").read_text()
    with pytest.raises(api.ContractError):
        JiraSprints(env(tmp_path, POKEPOD_JIRA_CREDENTIALS=str(tmp_path / "empty.env")), Opener()).update(
            {"site": "https://t.atlassian.net", "email": "a@b.c", "token": ""})


# --- watching the calls -----------------------------------------------------------------------------------------

def test_every_request_is_reported_with_its_answer_and_never_with_a_credential(tmp_path):
    seen = []
    body = json.dumps({"id": 13, "name": "Sprint 3", "state": "future", "originBoardId": 7}).encode()
    opener = Opener(body)
    j = connected(tmp_path, opener)
    j.observe(seen.append)
    j.create_sprint("Sprint 3", "7")
    e = seen[0]
    assert (e["method"], e["path"]) == ("POST", "/rest/agile/1.0/sprint") and e["request"] == json.dumps({"name": "Sprint 3", "originBoardId": 7})
    assert e["summary"] == 'sprint 13 "Sprint 3" is future' and isinstance(e["ms"], int)
    blob = json.dumps(seen)
    assert TOKEN not in blob and "me@x.com" not in blob and "Basic" not in blob


def test_a_refusal_is_reported_with_the_status_and_what_jira_said(tmp_path):
    seen = []
    err = urllib.error.HTTPError("u", 400, "Bad Request", {}, __import__("io").BytesIO(b'{"errorMessages": ["Sprint name too long"]}'))
    j = connected(tmp_path)
    j._open = Opener(error=err)
    j.observe(seen.append)
    with pytest.raises(api.ContractError, match="Sprint name too long"):
        j.create_sprint("S", "7")
    assert seen[0]["status"] == 400 and seen[0]["error"] == "Sprint name too long" and TOKEN not in json.dumps(seen)


def test_an_unreachable_jira_is_reported_without_a_status(tmp_path):
    seen = []
    j = connected(tmp_path)
    j._open = Opener(error=urllib.error.URLError("timed out"))
    j.observe(seen.append)
    with pytest.raises(api.ContractError):
        j.complete_sprint("5")
    assert seen[0]["status"] is None and "timed out" in seen[0]["error"]


def test_a_listener_that_raises_does_not_break_the_call(tmp_path):
    j = connected(tmp_path, Opener(b""))
    j.observe(lambda e: (_ for _ in ()).throw(RuntimeError("boom")))
    j.complete_sprint("5")  # no exception


def test_stopping_the_listener_stops_the_reports(tmp_path):
    seen = []
    j = connected(tmp_path, Opener(b""))
    j.observe(seen.append)
    j.observe(None)
    j.complete_sprint("5")
    assert seen == []


# --- walking issues to Done --------------------------------------------------------------------------------------

class FakeJira:
    """A Jira whose workflow offers, from each status, only the moves written in `flow`: {status: [(id, to, category)]}.
    Each issue starts in the status given, and a transition moves it. Records every call it answers."""
    CATEGORY = {}

    def __init__(self, flow, issues, categories):
        self.flow, self.status, self.categories, self.posted, self.gets = flow, dict(issues), categories, [], 0

    def __call__(self, req, timeout=0):
        path = req.full_url.split(".net", 1)[1]
        method = req.get_method()
        if "/search/jql" in path:
            body = json.dumps({"issues": [{"key": k, "fields": {"summary": f"s {k}", "status": self._status(v)}}
                                          for k, v in self.status.items()]}).encode()
        else:
            key = path.split("/issue/")[1].split("/")[0].split("?")[0]
            if method == "POST":
                tid = json.loads(req.data)["transition"]["id"]
                move = next(m for m in self.flow.get(self.status[key], []) if m[0] == tid)
                self.posted.append((key, self.status[key], move[1]))
                self.status[key] = move[1]
                body = b""
            elif path.endswith("/transitions"):
                body = json.dumps({"transitions": [
                    {"id": i, "name": f"to {to}", "to": {"name": to, "statusCategory": {"key": self.categories[to]}}}
                    for i, to in [(m[0], m[1]) for m in self.flow.get(self.status[key], [])]]}).encode()
            else:
                body = json.dumps({"fields": {"status": self._status(self.status[key])}}).encode()

        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return body
        return R()

    def _status(self, name):
        return {"name": name, "statusCategory": {"key": self.categories[name]}}


CATS = {"Open": "new", "Backlog": "new", "Ready for dev": "new", "In development": "indeterminate", "In review": "indeterminate",
        "Done": "done", "Won't do": "done"}
# a workflow like yours: nothing leads straight to Done from where tickets start
FLOW = {"Open": [("1", "Backlog")], "Backlog": [("2", "Ready for dev")], "Ready for dev": [("3", "In development")],
        "In development": [("4", "In review")], "In review": [("5", "Done"), ("6", "In development")]}


def walker(tmp_path, flow=FLOW, issues=None, cats=CATS):
    fake = FakeJira(flow, issues or {"FKST-1": "Open"}, cats)
    j = connected(tmp_path)
    j._open = fake
    return j, fake


def test_a_ticket_is_walked_through_each_move_the_workflow_offers_until_it_is_done(tmp_path):
    j, fake = walker(tmp_path, issues={"FKST-1": "Open"})
    r = j.finish_issue("FKST-1")
    assert r == {"outcome": "moved", "path": ["Open", "Backlog", "Ready for dev", "In development", "In review", "Done"]}
    assert [(a, b) for _, a, b in fake.posted][-1] == ("In review", "Done") and fake.status["FKST-1"] == "Done"


def test_a_ticket_already_done_is_left_alone(tmp_path):
    j, fake = walker(tmp_path, issues={"FKST-1": "Done"})
    assert j.finish_issue("FKST-1") == {"outcome": "already done", "path": ["Done"]} and fake.posted == []


def test_it_takes_the_move_that_leads_furthest_on_and_prefers_the_status_named_done(tmp_path):
    flow = {"Backlog": [("1", "Ready for dev"), ("2", "In development")], "In development": [("3", "Won't do"), ("4", "Done")]}
    j, fake = walker(tmp_path, flow=flow, issues={"FKST-1": "Backlog"})
    assert j.finish_issue("FKST-1")["path"] == ["Backlog", "In development", "Done"]  # skipped the to-do step, chose Done over Won't do


def test_it_never_goes_back_to_a_status_it_has_been_in_and_stops_when_there_is_nowhere_new(tmp_path):
    flow = {"Open": [("1", "Backlog")], "Backlog": [("2", "Open")]}
    j, fake = walker(tmp_path, flow=flow)
    r = j.finish_issue("FKST-1")
    assert "stuck at Backlog" in r["outcome"] and r["path"] == ["Open", "Backlog"]


def test_a_workflow_that_loops_without_reaching_done_stops_after_the_most_moves(tmp_path):
    statuses = [f"S{i}" for i in range(20)]
    flow = {a: [("1", b)] for a, b in zip(statuses, statuses[1:])}
    j, fake = walker(tmp_path, flow=flow, issues={"FKST-1": "S0"}, cats={s: "indeterminate" for s in statuses})
    r = j.finish_issue("FKST-1")
    assert "after 12 moves" in r["outcome"] and len(fake.posted) == 12


def test_a_refusal_from_jira_is_the_outcome_with_the_path_so_far_and_a_bad_key_is_refused_without_a_call(tmp_path):
    j = connected(tmp_path)
    j._open = Opener(error=urllib.error.HTTPError("u", 400, "Bad", {}, __import__("io").BytesIO(b'{"errors": {"resolution": "required"}}')))
    r = j.finish_issue("FKST-1")
    assert "HTTP 400" in r["outcome"] and "resolution: required" in r["outcome"] and r["path"] == []
    assert "not an issue key" in j.finish_issue("x/../y")["outcome"] and TOKEN not in json.dumps(r)


def test_the_sprints_tickets_are_read_with_their_statuses_and_categories(tmp_path):
    j, fake = walker(tmp_path, issues={"FKST-1": "Open", "FKST-2": "Done"})
    assert j.sprint_issues("3") == [{"key": "FKST-1", "summary": "s FKST-1", "status": "Open", "category": "new"},
                                    {"key": "FKST-2", "summary": "s FKST-2", "status": "Done", "category": "done"}]


def test_each_call_of_a_walk_is_reported_in_a_readable_line(tmp_path):
    j, fake = walker(tmp_path, issues={"FKST-1": "In review"})
    seen = []
    j.observe(seen.append)
    j.finish_issue("FKST-1")
    lines = [e["summary"] for e in seen]
    assert lines[0] == "status In review (indeterminate)" and lines[1] == "2 move(s): to Done \u2192 Done, to In development \u2192 In development"
