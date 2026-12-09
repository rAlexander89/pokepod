"""What the plugin asks Claude Code to do. The JQL, the read tools and the answer shape match the core's existing
Jira session (src/pokepod/adapters/tracker/jira_session.py); the plugin copies them because it may not import the core.
"""

from __future__ import annotations

import json

from .schema import SYNC_SCHEMA

# The Atlassian connector's tools, by the name Claude Code gives them: mcp__<server>__<tool>.
READ_TOOLS = [
    "mcp__atlassian__getAccessibleAtlassianResources",
    "mcp__atlassian__searchJiraIssuesUsingJql",
    "mcp__atlassian__getJiraIssue",
    "mcp__atlassian__getTransitionsForJiraIssue",
]

SYNC_JQL = ("assignee = currentUser() AND (sprint in openSprints() "
            "OR (sprint is EMPTY AND statusCategory != Done))")

FIELDS = ("summary, description, status, issuetype, priority, assignee, labels, project, updated, "
          "customfield_10020, issuelinks, comment")

SYSTEM_PROMPT = ("You are the Jira reader for the pokepod workflow. You use only the Atlassian tools, and you never "
                 "change anything in Jira.")


def sync_prompt(jql: str = SYNC_JQL) -> str:
    """The task for one sync: read the user's tickets, and answer with one JSON object in SYNC_SCHEMA's shape."""
    return f"""1. Call getAccessibleAtlassianResources and take the first site's id as cloudId.
2. Call searchJiraIssuesUsingJql with jql: {jql}
   Ask for these fields: {FIELDS}.
   Page through all results.
3. For each distinct project key, record the statuses seen on its tickets. For each ticket, call getTransitionsForJiraIssue and add each transition's target status too.

Reply with ONLY one JSON object, no prose. It must match this JSON Schema:
{json.dumps(SYNC_SCHEMA, indent=1)}
Use the sprint's own id from customfield_10020. Dates are Unix seconds.
Story points: Jira keeps them in a custom field whose id differs by site. Ask for customfield_10016 and customfield_10026 as well, and if the issue's field names show one called \"Story Points\" or \"Story point estimate\", use that one. Put its number in points (null when unset) and its id in a top-level \"points_field\"; \"\" when the site has none.
If the Atlassian tools are not available to you, or Jira refuses the read, reply with ONLY
{{"refused": "<one sentence saying why>"}} instead."""
