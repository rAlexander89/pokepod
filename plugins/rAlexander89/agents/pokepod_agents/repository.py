"""Reading and writing agent definitions. Every change is a new version row; nothing is overwritten."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Callable

from .schema import TABLE

AGENT_ID = re.compile(r"^[a-z][a-z0-9_-]*$")
EDITABLE = ("name", "role", "system_prompt", "personality", "task_template", "model", "tool_grants", "bot_email",
            "skills", "allowed_models")
MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]*$")  # a model's name goes on the command line
SKILL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")  # a skill's name is written into the agent's prompt


class AgentError(ValueError):
    """An agent cannot be created or changed as asked. The message says why."""


@dataclass(frozen=True)
class Definition:
    agent_id: str
    version: int
    name: str
    role: str
    system_prompt: str
    personality: str
    task_template: str
    model: str
    tool_grants: tuple[str, ...]
    bot_email: str
    updated_at: int
    skills: tuple[str, ...] = ()
    allowed_models: tuple[str, ...] = ()


_COLUMNS = ("agent_id, version, name, role, system_prompt, personality, task_template, model, tool_grants, "
            "bot_email, updated_at, skills, allowed_models")


def _from_row(row: tuple) -> Definition:
    (agent_id, version, name, role, system_prompt, personality, task_template, model, grants, bot_email,
     updated_at, skills, allowed) = row
    return Definition(agent_id, version, name, role, system_prompt, personality, task_template, model,
                      tuple(json.loads(grants)), bot_email, updated_at, tuple(json.loads(skills)),
                      tuple(json.loads(allowed)))


class AgentRepository:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], float] = time.time):
        self._conn = conn
        self._clock = clock

    def current(self, agent_id: str) -> Definition | None:
        row = self._conn.execute(
            f"select {_COLUMNS} from {TABLE} where agent_id = ? order by version desc limit 1", (agent_id,)).fetchone()
        return _from_row(row) if row else None

    def history(self, agent_id: str) -> list[Definition]:
        rows = self._conn.execute(
            f"select {_COLUMNS} from {TABLE} where agent_id = ? order by version desc", (agent_id,)).fetchall()
        return [_from_row(r) for r in rows]

    def list_current(self) -> list[Definition]:
        ids = [r[0] for r in self._conn.execute(f"select distinct agent_id from {TABLE} order by agent_id")]
        return [self.current(i) for i in ids]

    def create(self, agent_id: str, *, name: str, role: str, system_prompt: str, task_template: str,
               personality: str = "", model: str = "", tool_grants: tuple[str, ...] = (),
               bot_email: str = "", skills: tuple[str, ...] = (),
               allowed_models: tuple[str, ...] = ()) -> Definition:
        if not AGENT_ID.match(agent_id):
            raise AgentError("an agent id is lowercase letters, digits, _ or -, starting with a letter; "
                             f"got {agent_id!r}")
        if self.current(agent_id) is not None:
            raise AgentError(f"an agent called {agent_id!r} already exists; edit it instead")
        self._write(agent_id, 1, name=name, role=role, system_prompt=system_prompt, personality=personality,
                    task_template=task_template, model=model, tool_grants=tool_grants, bot_email=bot_email,
                    skills=skills, allowed_models=allowed_models)
        return self.current(agent_id)

    def update(self, agent_id: str, /, **changes) -> Definition:
        """A new version of the agent with the changed fields. The rest are carried over from the current version."""
        unknown = set(changes) - set(EDITABLE)
        if unknown:
            raise AgentError(f"these cannot be changed: {', '.join(sorted(unknown))}")
        current = self.current(agent_id)
        if current is None:
            raise AgentError(f"no agent called {agent_id!r}")
        fields = {f: getattr(current, f) for f in EDITABLE}
        fields.update(changes)
        self._write(agent_id, current.version + 1, **fields)
        return self.current(agent_id)

    def _write(self, agent_id: str, version: int, *, name: str, role: str, system_prompt: str, personality: str,
               task_template: str, model: str, tool_grants, bot_email: str, skills=(), allowed_models=()) -> None:
        for label, value in (("name", name), ("system prompt", system_prompt), ("task template", task_template)):
            if not str(value).strip():
                raise AgentError(f"the {label} cannot be empty")
        grants = tuple(tool_grants)
        chosen = tuple(dict.fromkeys(str(s).strip() for s in skills if str(s).strip()))
        for skill in chosen:
            if not SKILL_NAME.match(skill):
                raise AgentError(f"{skill!r} is not a skill name: use letters, digits, . _ : or -")
        models = tuple(dict.fromkeys(str(m).strip() for m in allowed_models if str(m).strip()))
        for name_of in (*models, *([model] if model else [])):
            if not MODEL_NAME.match(name_of):
                raise AgentError(f"{name_of!r} is not a model name")
        if model and models and model not in models:
            raise AgentError(f"the model {model!r} is not one of the models checked for this agent")
        self._conn.execute(
            f"insert into {TABLE} ({_COLUMNS}) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (agent_id, version, name, role, system_prompt, personality, task_template, model,
             json.dumps(list(grants)), bot_email, int(self._clock()), json.dumps(list(chosen)), json.dumps(list(models))))


def render(template: str, values: dict[str, str]) -> str:
    """Fill {{name}} placeholders from the values. A placeholder with no value becomes empty. Text inside a value is
    not read as a placeholder."""
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(values.get(m.group(1), "")), template)
