"""What the plugin asks Claude Code for: the JQL, the read tools, and the schema the answer must match."""

import json

from pokepod_jira.prompts import READ_TOOLS, SYNC_JQL, sync_prompt
from pokepod_jira.schema import SYNC_SCHEMA

WRITE_TOOLS = {"mcp__atlassian__transitionJiraIssue", "mcp__atlassian__editJiraIssue",
               "mcp__atlassian__createIssueLink"}


def test_the_prompt_carries_the_sync_jql_verbatim():
    assert SYNC_JQL in sync_prompt()
    assert "assignee = currentUser()" in SYNC_JQL


def test_the_prompt_embeds_the_schema_the_answer_is_checked_against():
    prompt = sync_prompt()
    start = prompt.index("{")  # the schema is the first JSON object in the prompt
    embedded = json.JSONDecoder().raw_decode(prompt[start:])[0]
    assert embedded == SYNC_SCHEMA


def test_the_prompt_asks_for_a_refusal_shape_when_the_connector_cannot_be_used():
    assert '{"refused": "<one sentence saying why>"}' in sync_prompt()


def test_the_read_tools_are_the_connector_read_tools_only():
    assert READ_TOOLS == [
        "mcp__atlassian__getAccessibleAtlassianResources",
        "mcp__atlassian__searchJiraIssuesUsingJql",
        "mcp__atlassian__getJiraIssue",
        "mcp__atlassian__getTransitionsForJiraIssue",
    ]
    assert not WRITE_TOOLS & set(READ_TOOLS)


def test_the_prompt_names_only_read_tools():
    prompt = sync_prompt()
    assert "searchJiraIssuesUsingJql" in prompt and "getTransitionsForJiraIssue" in prompt
    assert not any(tool.rsplit("__", 1)[1] in prompt for tool in WRITE_TOOLS)


def test_every_way_of_reading_jira_asks_only_for_my_tickets():
    from pokepod_jira import rest
    assert "assignee = currentUser()" in rest.SYNC_JQL and "assignee = currentUser()" in SYNC_JQL


