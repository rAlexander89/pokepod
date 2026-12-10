"""The agents pages: a list, an edit page with the version history, and the saves. Each save is a new version."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from pokepod import plugin_api as api

from .repository import AgentError, AgentRepository, Definition

TEMPLATES = Environment(loader=FileSystemLoader(str(Path(__file__).parent / "templates")),
                        autoescape=select_autoescape(["html"]))


def _when(epoch: int) -> str:
    return "the seed" if epoch == 0 else time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch))


@dataclass
class _View:
    """A definition as the page shows it: tool grants as text, the time as words."""
    agent_id: str
    name: str
    role: str
    system_prompt: str
    personality: str
    task_template: str
    model: str
    tool_grants_text: str
    bot_email: str
    version: int
    updated_at_text: str
    skills: tuple = ()
    allowed_models: tuple = ()

    @classmethod
    def of(cls, d: Definition) -> "_View":
        return cls(d.agent_id, d.name, d.role, d.system_prompt, d.personality, d.task_template, d.model,
                   ", ".join(d.tool_grants), d.bot_email, d.version, _when(d.updated_at), tuple(d.skills),
                   tuple(d.allowed_models))

    @classmethod
    def blank(cls) -> "_View":
        return cls("", "", "", "", "", "", "", "", "", 0, "")


def skill_choices(chosen: tuple) -> list[dict]:
    """The picker's rows: every skill found in the person's own skills, then any saved skill that was not found. A saved
    skill that is not found is checked and carries a warning, so it is seen and not silently dropped on the next save."""
    found = {s.name: s for s in api.find_skills()}
    rows = [{"name": s.name, "description": s.description, "checked": s.name in chosen, "found": True}
            for s in found.values()]
    rows += [{"name": n, "description": "", "checked": True, "found": False} for n in chosen if n not in found]
    return rows


def model_choices(chosen: tuple) -> list[dict]:
    """The published models, then any saved one that is not among them."""
    names = list(api.MODELS) + [m for m in chosen if m not in api.MODELS]
    return [{"name": m, "checked": m in chosen} for m in names]


def _fields(form) -> dict:
    picked = list(form.getlist("allowed_models")) if hasattr(form, "getlist") else list(form.get("allowed_models") or [])
    typed = [m.strip() for m in str(form.get("models_extra", "")).replace("\n", ",").split(",") if m.strip()]
    allowed = tuple(dict.fromkeys(str(m).strip() for m in picked + typed if str(m).strip()))
    grants = tuple(g.strip() for g in str(form.get("tool_grants", "")).split(",") if g.strip())
    chosen = list(form.getlist("skills")) if hasattr(form, "getlist") else list(form.get("skills") or [])
    extra = [s.strip() for s in str(form.get("skills_extra", "")).replace("\n", ",").split(",") if s.strip()]
    skills = tuple(dict.fromkeys(str(s).strip() for s in chosen + extra if str(s).strip()))
    return {"allowed_models": allowed, "skills": skills, "name": str(form.get("name", "")).strip(), "role": str(form.get("role", "")).strip(),
            "system_prompt": str(form.get("system_prompt", "")), "personality": str(form.get("personality", "")),
            "task_template": str(form.get("task_template", "")), "model": str(form.get("model", "")).strip(),
            "tool_grants": grants, "bot_email": str(form.get("bot_email", "")).strip()}


def shell_rows(grants) -> list[dict]:
    """Per role that can have the run_command tool: whether it is on and the patterns allowed. The allowlist is edited in the
    core's Settings page; here it is only shown. `grants` is Host.run_command_grants(), or None when the host has none."""
    rows = []
    for role, entries in (grants or {}).items():
        entries = [e for e in entries if e.get("pattern")]
        rows.append({"role": role, "on": bool(entries),
                     "patterns": [{"pattern": e["pattern"], "network": e.get("network") is True} for e in entries]})
    return rows


def list_page(repo: AgentRepository, grants=None) -> str:
    agents = [_View.of(d) for d in repo.list_current()]
    return TEMPLATES.get_template("list.html").render(title="Agents", agents=agents, error=None, agent=_View.blank(),
                                                      action="/agents-admin/create", create=True,
                                                      skill_rows=skill_choices(()), shell=shell_rows(grants),
                                                      model_rows=model_choices(()))


def edit_page(repo: AgentRepository, agent_id: str, error: str | None = None, grants=None) -> str | None:
    current = repo.current(agent_id)
    if current is None:
        return None
    history = [_View.of(d) for d in repo.history(agent_id)]
    return TEMPLATES.get_template("edit.html").render(
        title=current.name, agent=_View.of(current), history=history, error=error,
        action=f"/agents-admin/{agent_id}", create=False, skill_rows=skill_choices(tuple(current.skills)),
        shell=[r for r in shell_rows(grants) if r["role"] in (current.agent_id, current.role)],
        model_rows=model_choices(tuple(current.allowed_models)))


def save_edit(repo: AgentRepository, agent_id: str, form) -> tuple[int, str]:
    """Returns (status, location or page). Errors re-show the edit page with the message."""
    try:
        repo.update(agent_id, **_fields(form))
    except AgentError as e:
        return 400, edit_page(repo, agent_id, error=str(e)) or "no such agent"
    return 303, f"/agents-admin/{agent_id}"


def save_new(repo: AgentRepository, form) -> tuple[int, str]:
    agent_id = str(form.get("agent_id", "")).strip()
    try:
        repo.create(agent_id, **_fields(form))
    except AgentError as e:
        page = TEMPLATES.get_template("list.html").render(
            title="Agents", agents=[_View.of(d) for d in repo.list_current()], error=str(e),
            agent=_View.blank(), action="/agents-admin/create", create=True, skill_rows=skill_choices(()),
            model_rows=model_choices(()))
        return 400, page
    return 303, f"/agents-admin/{agent_id}"
