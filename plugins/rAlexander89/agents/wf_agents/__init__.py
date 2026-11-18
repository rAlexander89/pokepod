"""The agent definitions, as a wf plugin.

An agent is a row in this plugin's table. Each edit writes a new version row, so a run can keep the version it started
with. The standard agents are seeded on upgrade from the files in seeds/.
"""

from __future__ import annotations

from wf import plugin_api as api

from .schema import STEPS

IDENTITY = "rAlexander89/agents"


class Plugin:
    manifest = api.Manifest(
        name=IDENTITY, version="0.1.0", api=">=0.1,<0.2",
        source="https://github.com/rAlexander89/wf-plugin-agents", settings_version=1)

    def register(self, host: api.Host) -> None:
        host.migrations(IDENTITY, STEPS)
