from pokepod_jira.prompts import sync_prompt
from pokepod_jira.rest import FIELDS, JiraRest


def test_the_points_field_is_found_by_name_asked_for_and_remembered(tmp_path):
    rest = JiraRest(env={"POKEPOD_JIRA_CREDENTIALS": str(tmp_path / "jira.env")})
    rest._request = lambda method, path, *a, **k: [{"id": "customfield_10026", "name": "Story Points"}]
    assert rest._find_points_field() == "customfield_10026" and rest.points_field() == "customfield_10026"
    assert "customfield_10026," in FIELDS.format(sprint="s", points="customfield_10026,")
    assert "Story Points" in sync_prompt()
