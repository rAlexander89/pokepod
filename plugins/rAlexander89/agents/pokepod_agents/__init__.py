"""The agent definitions, as a pokepod plugin.

An agent is a row in this plugin's table. Each edit writes a new version row, so a run can keep the version it started
with. The standard agents are seeded on upgrade from the files in seeds/. The plugin adds a page to the navigation,
where the agents are listed, edited, and created.
"""

from __future__ import annotations

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from pokepod import plugin_api as api

from . import pages
from .repository import AgentRepository
from .schema import STEPS

IDENTITY = "rAlexander89/agents"


async def _posted(request: Request):
    """The form, read first, so the handler can be a plain `def` and run off the server's event loop."""
    return await request.form()


class Plugin:
    manifest = api.Manifest(
        name=IDENTITY, version="0.1.0", api=">=0.1,<0.2",
        source="https://github.com/rAlexander89/pokepod-plugin-agents", settings_version=1)

    def register(self, host: api.Host) -> None:
        host.migrations(IDENTITY, STEPS)
        host.provide("AgentDefinitions", "table", lambda: _Definitions(host))
        def repo() -> tuple[AgentRepository, object]:
            conn = host.store()
            return AgentRepository(conn), conn

        def grants():
            """What each role may run with run_command, read from the host. A host without it shows nothing."""
            try:
                return host.run_command_grants()
            except Exception:
                return None

        def list_screen(request: Request) -> str:
            r, conn = repo()
            try:
                return pages.list_page(r, grants())
            finally:
                conn.close()

        def edit_screen(agent_id: str) -> HTMLResponse:
            r, conn = repo()
            try:
                html = pages.edit_page(r, agent_id, grants=grants())
            finally:
                conn.close()
            if html is None:
                return HTMLResponse("no such agent", status_code=404)
            return HTMLResponse(html)

        def save_edit(agent_id: str, form=Depends(_posted)):
            r, conn = repo()
            try:
                status, out = pages.save_edit(r, agent_id, form)
            finally:
                conn.close()
            return RedirectResponse(out, status_code=303) if status == 303 else HTMLResponse(out, status_code=status)

        def create(form=Depends(_posted)):
            r, conn = repo()
            try:
                status, out = pages.save_new(r, form)
            finally:
                conn.close()
            return RedirectResponse(out, status_code=303) if status == 303 else HTMLResponse(out, status_code=status)

        host.screen("/agents-admin", list_screen, tab="Agents")
        host.route("/agents-admin/create", create, methods=("POST",))
        host.route("/agents-admin/{agent_id}", edit_screen, methods=("GET",))
        host.route("/agents-admin/{agent_id}", save_edit, methods=("POST",))


class _Definitions:
    """The agents' instructions, read from the table at the time of the run: the current version's system prompt,
    followed by its personality when it has one."""

    def __init__(self, host: api.Host):
        self._host = host

    def _current(self, agent_id: str):
        conn = self._host.store()
        try:
            current = AgentRepository(conn).current(agent_id)
        finally:
            conn.close()
        if current is None:
            raise api.ContractError(f"no agent called {agent_id!r}", retryable=False)
        return current

    def system_prompt(self, agent_id: str) -> str:
        current = self._current(agent_id)
        if not current.personality.strip():
            return current.system_prompt
        return current.system_prompt.rstrip() + "\n\n## Your personality\n" + current.personality.strip() + "\n"

    def tool_grants(self, agent_id: str) -> tuple[str, ...]:
        return tuple(self._current(agent_id).tool_grants)

    def skills(self, agent_id: str) -> tuple[str, ...]:
        return tuple(self._current(agent_id).skills)

    def models(self, agent_id: str) -> tuple[str, tuple[str, ...]]:
        current = self._current(agent_id)
        return current.model, tuple(current.allowed_models)

    def version(self, agent_id: str) -> int:
        return self._current(agent_id).version
