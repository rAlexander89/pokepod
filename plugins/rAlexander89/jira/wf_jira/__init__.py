"""Jira, as a wf plugin. It imports only wf.plugin_api and the standard library.

What it adds, under the name "jira":
- an ItemSource: the user's Jira tickets, read through Claude Code's Atlassian connector (one agent run per sync),
  and written to the board through the core's board tables and outbox (see README for the debt this carries).
- a SprintManager: read, create and close sprints through Jira's REST API, which the connector cannot do. It asks the
  user for the site, email and API token, and keeps them in an owner-only file.

The plugin is registered through the entry point `rAlexander89.jira`, and described by wf-plugin.toml.
The core supplies the factory's keyword arguments: the AgentRunner, the board's tickets, outbox and sync, the scratch
folder, the model, and the actor and origin the board's own writes use.
"""

from __future__ import annotations

from wf import plugin_api as api

from .source import JiraItemSource
from .sprints import JiraSprints


def _item_source(notify, **kwargs) -> JiraItemSource:
    """The factory the core calls for the 'jira' item source. `notify` raises a notice to the user."""
    return JiraItemSource(notify=notify, **kwargs)


class Plugin:
    manifest = api.Manifest(
        name="rAlexander89/jira", version="0.1.0", api=">=0.1,<0.2",
        source="https://github.com/rAlexander89/wf-plugin-jira",
        provides=("ItemSource", "SprintManager"), settings_version=1)

    def register(self, host: api.Host) -> None:
        host.provide("ItemSource", "jira", lambda **kwargs: _item_source(host.notify, **kwargs))
        host.provide("SprintManager", "jira", lambda: JiraSprints())


__all__ = ["JiraItemSource", "JiraSprints", "Plugin"]
