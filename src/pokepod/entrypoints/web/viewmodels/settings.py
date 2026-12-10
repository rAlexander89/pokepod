"""The Settings page: one box for each box a plugin registered, with its fields, its current non-secret values and its
one-line status. A secret is never read back to the page."""

from __future__ import annotations

from dataclasses import dataclass, field

from pokepod.domain.delivery.pokerun import EXPLAIN
from pokepod.domain.execution import command_policy
from pokepod.domain.execution.model import CLAUDE_CODE_ACCESS_ALLOWS
from pokepod.domain.shared.automation import AUTOPILOT, PRESETS, STEPS
from pokepod.domain.shared.concurrency import ROLES
from pokepod.entrypoints.web.viewmodels.polling import polling_rows
from pokepod.entrypoints.web.viewmodels.base import ViewModel


@dataclass
class SettingsViewModel(ViewModel):
    template = "settings.html"
    active = "settings"
    boxes: list = field(default_factory=list)
    message: str = ""
    failed: bool = False
    claude_access: bool = False  # Claude Code access, which a person turns on here or with `pokepod model set`
    claude_view: dict = field(default_factory=dict)  # where it stands: on, off but allowed, disallowed, not installed, not signed in
    claude_allows: str = ""
    claude_problems: list = field(default_factory=list)  # why access will not work yet: no claude CLI, not signed in
    project: dict = field(default_factory=dict)  # how to test and start the repo: test_cmd, app_cmd, app_url
    pokerun_approval: bool = False  # each PokeRun plan waits for a person
    rotation_on: bool = True  # staff's planning model changes from ticket to ticket
    intake_on: bool = True
    qa_planner_on: bool = True
    work_review_on: bool = True
    polling: list = field(default_factory=list)
    stale_after: int = 4
    version_installed: str = ""
    prediction_on: bool = True  # a prediction agent runs after each plan
    telemetry_consent: str = ""
    telemetry_share: str = ""
    pokerun_explain: str = ""
    automation: dict = field(default_factory=dict)  # the Automation box: the preset, a row per step, what is saved
    concurrency: dict = field(default_factory=dict)  # the Concurrency box: total, a row per role, the repo switches
    command_roles: list = field(default_factory=list)  # run_command per role: [{role, on, text, entries}]
    command_presets: list = field(default_factory=list)  # ready-made entries this repo's files suggest
    command_howto: str = ""
    setup: dict = field(default_factory=dict)  # where setup stands: rows, done, total
    allow_add: dict = field(default_factory=dict)  # a pattern an agent asked for, put in its role's box to confirm: {role, pattern}
    apps_unset: list = field(default_factory=list)  # candidate apps while the repo holds several and none is set up

    @classmethod
    def load(cls, container, message: str = "", failed: bool = False, commands_role: str = "",
             commands_add: str = "") -> "SettingsViewModel":
        boxes = []
        for box in container.plugins.registry.settings_boxes:
            try:
                values = dict(box.values()) if box.values else {}
            except Exception:  # a plugin that cannot read its values must not break the page
                values = {}
            try:
                status = box.status() if box.status else ""
            except Exception as e:
                status = f"could not read the status: {e}"
            boxes.append({"key": box.key, "plugin": box.plugin, "title": box.title, "help": box.help, "status": status,
                          "fields": [{"name": f.name, "label": f.label, "kind": f.kind, "placeholder": f.placeholder,
                                      "help": f.help, "readonly": f.readonly,
                                      "value": "yes" if f.kind == "checkbox" and f.readonly
                                      else "" if f.kind == "password" else values.get(f.name, "")}
                                     for f in box.fields]})
        access = container.config().model.claude_code_access
        try:
            checks = container.machine_checks.run_checks(claude_code_access=access,
                                                         access_disallowed=container.claude_access().disallowed(container.config()))
        except Exception:  # the page must load even when `claude` cannot be asked
            checks = []
        try:
            claude_view = container.claude_access().view()
        except Exception:
            claude_view = {"state": "", "can_enable": False, "request": "", "headline": "", "fix": "", "auto": False}
        problems = [f"{c.name}: {c.detail}" for c in checks if c.failed and c.name in ("claude cli", "claude login")]
        roles = [{"role": role, "on": bool(entries), "entries": entries, "text": command_policy.entries_to_text(entries)}
                 for role, entries in container.command_grants().items()]
        snap = container.setup_service().snapshot()
        setup = {"done": snap["done"], "total": snap["total"], "left": len(snap["left"]),
                 "rows": [{"id": x.step.id, "title": x.step.title, "state": x.state, "reason": x.reason} for x in snap["statuses"]]}
        allow = {}
        pattern = " ".join(commands_add.split())[:160]
        for r in roles:  # a link from a flag: the command it asked for, added to that role's list for the person to confirm
            if pattern and r["role"] == commands_role:
                if pattern not in r["text"].splitlines():
                    r["text"] = (r["text"].rstrip("\n") + "\n" if r["text"].strip() else "") + pattern
                allow = {"role": r["role"], "pattern": pattern}
        return cls(boxes=boxes, allow_add=allow, apps_unset=container.apps_unset(), setup=setup, message=message, failed=failed, claude_access=access, claude_view=claude_view,
                   claude_allows=CLAUDE_CODE_ACCESS_ALLOWS, claude_problems=problems, command_roles=roles,
                   command_presets=container.command_presets(), command_howto=command_policy.HOW_TO_ENABLE,
                   concurrency=_concurrency(container), automation=_automation(container),
                   project=container.project_commands(),
                   intake_on=container.settings().intake,
                   qa_planner_on=container.settings().qa_planner, work_review_on=container.settings().work_review,
                   polling=polling_rows(container), stale_after=container.config().agents.stale_after_hours,
                   version_installed=container.version_facts()["installed"],
                   prediction_on=container.settings().usage_prediction,
                   rotation_on=container.settings().plan_model_rotation,
                   telemetry_consent=container.settings().telemetry_consent, telemetry_share=container.settings().telemetry_share,
                   pokerun_approval=container.settings().pokerun_approval, pokerun_explain=EXPLAIN)


def _automation(container) -> dict:
    """The Automation box: which steps the loop starts by itself."""
    settings = container.settings()
    chosen = settings.automation
    steps = [{"id": x.id, "name": x.name, "does": x.does, "locked": x.locked, "auto": chosen.runs(x.id)} for x in STEPS]
    if not settings.pokerun_approval:
        steps = [row for row in steps if row["id"] != "pokerun_approval"]
    if not settings.plan_approval:  # say what the config really does
        for row in steps:
            if row["id"] == "plan_approval":
                row["locked"] = "off in your config"
                row["does"] = "agents.plan_approval is false, so a finished plan goes straight to Dev."
    return {
        "on": chosen.on, "legacy": chosen.legacy, "preset": chosen.preset, "steps": steps,
        "shown": ",".join(x["id"] for x in steps if x["auto"]), "autopilot": ",".join(sorted(AUTOPILOT)),
        "presets": [{"id": i, "name": n, "does": d} for i, n, d in PRESETS],
    }


def _concurrency(container) -> dict:
    """The Concurrency box: how many runs at once, in total and per role, and whether each repo's tests may run side by side."""
    c = container.config()
    limits = container.settings().limits
    safe = set(c.agents.parallel_safe_repos)
    return {
        "total": limits.total, "base_port": c.agents.app_base_port,
        "roles": [{"role": r, "value": c.agents.max_concurrent.get(r, ""), "effective": limits.limit_for(r)} for r in ROLES],
        "repos": [{"name": r.name, "safe": r.name in safe} for r in c.repos],
        "multiplies": limits.total > 1 or any(limits.limit_for(r) > 1 for r in ROLES),
    }
