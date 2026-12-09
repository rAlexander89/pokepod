"""Jira, as a pokepod plugin. It imports only pokepod.plugin_api and the standard library.

What it adds, under the name "jira":
- an ItemSource: the user's Jira tickets, read through Claude Code's Atlassian connector (one agent run per sync),
  and written to the board through the core's board tables and outbox (see README for the debt this carries).
- a SprintManager: read, create and close sprints through Jira's REST API, which the connector cannot do. It asks the
  user for the site, email and API token, and keeps them in an owner-only file.

The plugin is registered through the entry point `rAlexander89.jira`, and described by pokepod-plugin.toml.
The core supplies the factory's keyword arguments: the AgentRunner, the board's tickets, outbox and sync, the scratch
folder, the model, and the actor and origin the board's own writes use.
"""

from __future__ import annotations

from pokepod import plugin_api as api

from .source import JiraItemSource
from .rest import JiraRest
from .sprints import JiraSprints


def _item_source(notify, **kwargs) -> JiraItemSource:
    """The factory the core calls for the 'jira' item source. `notify` raises a notice to the user."""
    return JiraItemSource(notify=notify, rest=JiraRest(), **kwargs)


class Plugin:
    manifest = api.Manifest(
        name="rAlexander89/jira", version="0.1.0", api=">=0.1,<0.2",
        source="https://github.com/rAlexander89/pokepod-plugin-jira",
        provides=("ItemSource", "SprintManager", "TrackerClient"), settings_version=1)

    def register(self, host: api.Host) -> None:
        host.provide("ItemSource", "jira", lambda **kwargs: _item_source(host.notify, **kwargs))
        host.provide("SprintManager", "jira", lambda: JiraSprints())
        host.provide("TrackerClient", "jira", lambda: JiraRest())
        sprints = JiraSprints()

        def save(values):
            if "points_field" in values:
                sprints.save_points_field(values["points_field"])
            kept = sprints.public_values()
            unchanged = (not values.get("token") and values.get("site", "").rstrip("/") == kept["site"]
                         and values.get("email", "") == kept["email"])
            return "Saved." if unchanged else sprints.update(values)

        host.settings_box(
            "connection", "Jira connection",
            [api.SettingField("site", "Jira site", "url", "https://yourteam.atlassian.net"),
             api.SettingField("email", "Account email", "email", "you@company.com"),
             api.SettingField("token", "API token", "password", "API token",
                              help="Create one at id.atlassian.com/manage-profile/security/api-tokens. It is checked with "
                                   "Jira, kept in an owner-only file on this machine, and never shown again."),
             api.SettingField("points_field", "Story points field", "text", "found at the next sync",
                              help="The id of Jira's story points field, such as customfield_10016. Leave it empty and it "
                                   "is found by name (Story Points or Story point estimate)."),
             api.SettingField("only_mine", "Only my tickets", "checkbox", readonly=True,
                              help="Pokepod reads and works only the tickets assigned to you. Every Jira read asks for "
                                   "assignee = currentUser(), so a teammate's ticket never reaches this machine. "
                                   "This is fixed in the alpha.")],
            save=save, values=sprints.public_values, status=sprints.status,
            help="pokepod reads your tickets and their sprints from Jira with this account.")


__all__ = ["JiraItemSource", "JiraRest", "JiraSprints", "Plugin"]
