"""Sprints through Jira's REST API, and the credentials the user is asked for."""
import json
import os
import stat
import urllib.error

import pytest

from wf import plugin_api as api
from wf_jira.sprints import JiraSprints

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
    return {"WF_JIRA_CREDENTIALS": str(tmp_path / "jira.env"), **extra}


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
    assert j.public_values() == {"site": "https://team.atlassian.net", "email": "me@x.com"}
    assert TOKEN not in j.status() and TOKEN not in json.dumps(j.public_values())
    assert j.status() == "Connected as me@x.com at https://team.atlassian.net."
    assert JiraSprints(env(tmp_path)).__class__ and JiraSprints({"WF_JIRA_CREDENTIALS": str(tmp_path / "none.env")}).status() == "Not connected."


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
        JiraSprints(env(tmp_path, WF_JIRA_CREDENTIALS=str(tmp_path / "empty.env")), Opener()).update(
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


# --- moving issues to Done ---------------------------------------------------------------------------------------

class Router:
    """Answers each Jira call by its method and path, and records the transitions that were posted."""
    def __init__(self, issues): self.issues, self.posted = issues, []

    def __call__(self, req, timeout=0):
        path = req.full_url.split(".net", 1)[1]
        key = path.split("/issue/")[1].split("/")[0].split("?")[0]
        status, transitions = self.issues[key]
        if req.get_method() == "POST":
            self.posted.append((key, json.loads(req.data)))
            body = b""
        elif path.endswith("/transitions"):
            body = json.dumps({"transitions": transitions}).encode()
        else:
            body = json.dumps({"fields": {"status": status}}).encode()

        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return body
        return R()


def t(id, name, category):
    return {"id": id, "name": name, "to": {"name": name, "statusCategory": {"key": category}}}


def finisher(tmp_path, issues):
    router = Router(issues)
    j = connected(tmp_path)
    j._open = router
    return j, router


def test_a_ticket_not_done_is_moved_with_the_transition_that_leads_to_a_done_status(tmp_path):
    j, r = finisher(tmp_path, {"FKST-1": ({"name": "Backlog", "statusCategory": {"key": "new"}},
                                          [t("11", "In Progress", "indeterminate"), t("31", "Done", "done")])})
    assert j.finish_issues(["FKST-1"]) == {"FKST-1": "moved"}
    assert r.posted == [("FKST-1", {"transition": {"id": "31"}})]


def test_the_transition_named_done_is_preferred_when_several_lead_to_done_statuses(tmp_path):
    j, r = finisher(tmp_path, {"FKST-1": ({"name": "Open", "statusCategory": {"key": "new"}},
                                          [t("41", "Won't do", "done"), t("31", "Done", "done")])})
    j.finish_issues(["FKST-1"])
    assert r.posted == [("FKST-1", {"transition": {"id": "31"}})]


def test_a_ticket_already_done_is_left_alone(tmp_path):
    j, r = finisher(tmp_path, {"FKST-1": ({"name": "Done", "statusCategory": {"key": "done"}}, [])})
    assert j.finish_issues(["FKST-1"]) == {"FKST-1": "already done"} and r.posted == []


def test_a_ticket_with_no_way_to_done_says_so_and_does_not_stop_the_others(tmp_path):
    j, r = finisher(tmp_path, {"FKST-1": ({"name": "Backlog", "statusCategory": {"key": "new"}}, [t("11", "In Progress", "indeterminate")]),
                               "FKST-2": ({"name": "Open", "statusCategory": {"key": "new"}}, [t("31", "Done", "done")])})
    out = j.finish_issues(["FKST-1", "FKST-2"])
    assert "no transition to a Done status from Backlog" in out["FKST-1"] and out["FKST-2"] == "moved"
    assert [k for k, _ in r.posted] == ["FKST-2"]


def test_a_refusal_from_jira_is_the_reason_for_that_ticket_and_a_bad_key_is_refused_without_a_call(tmp_path):
    j = connected(tmp_path)
    j._open = Opener(error=urllib.error.HTTPError("u", 400, "Bad", {}, __import__("io").BytesIO(b'{"errors": {"resolution": "required"}}')))
    out = j.finish_issues(["FKST-1", "x/../y"])
    assert "HTTP 400" in out["FKST-1"] and "resolution: required" in out["FKST-1"] and "not an issue key" in out["x/../y"]
    assert TOKEN not in json.dumps(out)
