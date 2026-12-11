"""The setup stepper: where each step stands, the current step's controls, and what a save would change.

A step's controls show what is saved now and change nothing until Save. A save that would overwrite a value shows old and
new and waits for a yes. Saves go through the same Container methods Settings uses."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace

from pokepod.domain.execution.model import CLAUDE_CODE_ACCESS_ALLOWS
from pokepod.domain.workspace import setup_steps as steps
from pokepod.domain.workspace.config import ConfigError, board_id
from pokepod.domain.workspace.repo_path import absolute
from pokepod.entrypoints.web.viewmodels.base import ViewModel

ORDER = list(steps.IDS)
CONSEQUENCES = {"manual": "Nothing starts by itself. You start every step.",
                "autopilot": "You start research, approve the plan and dispatch. Everything between runs by itself."}


def _next(step_id: str) -> str:
    i = ORDER.index(step_id)
    return ORDER[min(i + 1, len(ORDER) - 1)]


def _prev(step_id: str) -> str:
    return ORDER[max(ORDER.index(step_id) - 1, 0)]


@dataclass
class SetupViewModel(ViewModel):
    template = "setup.html"
    active = "settings"
    step: dict = field(default_factory=dict)
    steps: list = field(default_factory=list)
    done: int = 0
    total: int = 10
    new: bool = False
    message: str = ""
    failed: bool = False
    card: dict | None = None  # what the last press found, changed and leaves to do (result_card.py)
    confirm: dict | None = None  # {changes, hidden}: a save that would overwrite waits for a yes
    data: dict = field(default_factory=dict)
    prev: str = ""
    next: str = ""
    finished: bool = False
    resolutions: list = field(default_factory=list)  # a fix to offer for each failure on this step
    coverage: str = ""
    typed: dict = field(default_factory=dict)  # what a refused save held, so the form is not wiped
    ready: bool = True  # there is something on this step to test

    @classmethod
    def load(cls, container, step_id: str = "", message: str = "", failed: bool = False, card=None, confirm=None,
             note: dict | None = None, checked=None, typed: dict | None = None) -> "SetupViewModel":
        snap = container.setup_service().snapshot()
        sts = snap["statuses"]
        current = step_id if step_id in steps.IDS else snap["resume"]
        rows = [{"id": s.step.id, "title": s.step.title, "state": s.state, "reason": s.reason, "n": i + 1,
                 "current": s.step.id == current} for i, s in enumerate(sts)]
        status = next(s for s in sts if s.step.id == current)
        step = {"id": current, "n": ORDER.index(current) + 1, "title": status.step.title, "why": status.step.why,
                "state": status.state, "reason": status.reason, "testable": bool(status.step.test),
                "skip_costs": status.step.skip_costs}
        return cls(step=step, steps=rows, done=snap["done"], total=snap["total"], new=snap["new"], message=message,
                   failed=failed, card=card, confirm=confirm, data=_data(container, current, sts),
                   prev=_prev(current) if current != ORDER[0] else "", next=_next(current) if current != ORDER[-1] else "",
                   finished=snap["finished"], typed=typed or {}, ready=_ready(container, current),
                   resolutions=_resolutions(container, current, checked and {"ok": checked.ok, "message": checked.message,
                                                                            "lines": list(checked.lines)}, note), coverage=container.resolution_coverage() if current == "summary" else "")


def _resolutions(container, step_id: str, result, note) -> list:
    """What to do about each failure on this step, whether it was just found by Test it or was already open when the page loaded."""
    from pokepod.entrypoints.web.viewmodels import resolution
    try:
        found = container.step_failures(step_id, result)
    except Exception:
        return []
    return resolution.cards(container, found, f"/setup/{step_id}", note)


def _ready(container, step_id: str) -> bool:
    c = container.config()
    return bool(c.boards) if step_id == "jira" else bool(c.repos) if step_id == "repos" else True


def _claude(container) -> dict:
    """Where Claude Code access stands, for the machine step (the button, or who can turn it on) and for step 6 (what
    agents run on). A machine that cannot be asked shows the state as not installed, never a failed page."""
    try:
        view = container.claude_access().view()
    except Exception:
        view = {"state": "not_installed", "headline": "Claude Code could not be checked", "detail": "", "fix": "", "on": False,
                "can_enable": False, "request": "", "auto": False, "provider": "", "model": "", "agent_model": ""}
    view["allows"] = CLAUDE_CODE_ACCESS_ALLOWS
    return view


def _data(container, step_id: str, sts) -> dict:
    c = container.config()
    if step_id == "jira":
        return {"boards": [{"ref": b.ref, "label": b.label} for b in c.boards]}
    if step_id == "repos":
        return {"repos": [{"name": r.name, "path": r.path, "forge": r.forge, "host": r.host, "remote": r.remote}
                          for r in c.repos], "options": container.source_control_options(), "nearby": container.nearby_repos()}
    if step_id == "commands":
        return container.project_commands()
    if step_id == "apps":
        view = container.apps_view()
        saved = bool(c.agents.apps) or bool(c.agents.app_cmd.strip()) or bool(c.agents.app_url.strip())
        return {"apps": view["apps"], "saved": saved, "found": len(view["found"]), "found_apps": view["found"][:4], "review": view.get("review", []),
                "needs_setup": view["needs_setup"], "scout": container.scout_view() if c.repos else [],
                "skipped": view["skipped"], "has_repo": bool(c.repos), "app_cmd": c.agents.app_cmd}
    if step_id == "machine":
        return {"claude": _claude(container)}
    if step_id == "agent_commands":
        return {"claude": _claude(container), "roles": [{"role": r, "patterns": [e["pattern"] for e in entries]} for r, entries in sorted(c.agents.commands.items())]}
    if step_id == "automation":
        return {"preset": "autopilot" if c.agents.auto_run else "manual", "total": c.agents.max_concurrent_runs,
                "consequences": CONSEQUENCES}
    if step_id == "integrations":
        return {"enabled": c.enabled_plugins(), "loaded": sorted(container.plugins.manifests)}
    if step_id == "sharing":
        return {"consent": c.telemetry.consent, "share": c.telemetry.share}
    if step_id == "summary":
        return {"rows": [{"title": s.step.title, "id": s.step.id, "state": s.state, "reason": s.reason,
                          "costs": s.step.skip_costs if s.state in (steps.NOT_STARTED, steps.ATTENTION, steps.SKIPPED) else ""}
                         for s in sts[:-1]]}
    return {}


class SetupSave:
    """A save: refused with a message, held for a confirm, or applied. Returns (message, failed, confirm)."""

    @staticmethod
    def run(container, step_id: str, form: dict, yes: bool) -> tuple[str, bool, dict | None]:
        try:
            old, new, apply = _plan(container, step_id, form)
        except (ConfigError, ValueError) as e:
            return str(e), True, None
        if not yes and (changed := steps.changes(old, new)):
            hidden = [(k, v) for k, v in form.items() if k != "confirm"]
            return "", False, {"changes": changed, "hidden": hidden}
        try:
            return apply(), False, None
        except (ConfigError, ValueError) as e:
            return str(e), True, None


def _plan(container, step_id: str, form: dict):
    """(old values, new values, what applies them), or a refusal. Nothing is changed here."""
    c = container.config()
    if step_id == "jira":
        ref = str(form.get("ref", "")).strip()
        if not ref:
            raise ValueError("Paste your Jira board's address, or type its number.")

        try:
            board_id(ref)
        except ConfigError:
            raise ValueError(f"'{ref[:80]}' is not a board address or number. Open the board in Jira and copy the address "
                             "from your browser: it ends in /boards/ and a number.") from None

        def add():
            cfg, label = container.config(), str(form.get("label", "")).strip()
            if not cfg.add_board("jira", ref, label):  # linked already: the saved value sits in the form, so this is a retest
                cfg.boards = [replace(b, label=label or b.label) if b.ref == board_id(ref) else b for b in cfg.boards]
                cfg.boards.sort(key=lambda b: b.ref == board_id(ref))  # the one just pressed is the one the card is about
            container.save_config(cfg)
            return "Saved. The board is linked."
        return {}, {"board": ref}, add
    if step_id == "repos":
        return _plan_repos(container, c, form)
    if step_id == "commands":
        have = container.project_commands()
        new = {k: str(form.get(k, "")).strip() for k in ("test_cmd", "install_cmd", "build_cmd")}
        new = {k: v for k, v in new.items() if v}  # an empty box leaves a command as it is; Settings clears one
        if not new:
            raise ValueError("Type a command to save one, or press Skip for now.")

        def save():
            container.set_project_commands(test_cmd=new.get("test_cmd"), install_cmd=new.get("install_cmd"),
                                           build_cmd=new.get("build_cmd"))
            return "Saved. The next run uses these commands."
        return {k: have.get(k, "") for k in new}, new, save
    if step_id == "apps":
        if form.get("action") != "none":
            raise ValueError("Open Apps to add the apps to test, or choose that there is no app to test.")
        saved = c.agents.app_cmd.strip()

        def none():
            container.set_project_commands(app_cmd="none")
            return "Saved. Browser checks are off for this repo."
        return ({"app_cmd": saved} if saved else {}), {"app_cmd": "none"}, none
    if step_id == "automation":
        preset = str(form.get("preset", ""))
        if preset not in ("manual", "autopilot"):
            raise ValueError("Choose how automatic Pokepod should be.")
        try:
            total = max(1, min(32, int(str(form.get("total", "1") or "1"))))
        except ValueError:
            raise ValueError("The number of runs at once must be a whole number.") from None
        chosen = bool(c.agents.auto_run or c.agents.automation or c.agents.max_concurrent_runs != 1)
        old = {"how automatic": "autopilot" if c.agents.auto_run else "manual", "runs at once": c.agents.max_concurrent_runs} if chosen else {}

        def save():
            container.set_automation(preset)
            container.set_concurrency(total, c.agents.max_concurrent)
            return "Saved."
        return old, {"how automatic": preset, "runs at once": total}, save
    if step_id == "sharing":
        answer = str(form.get("answer", ""))
        if answer not in ("yes", "private", "no"):
            raise ValueError("Choose yes or no. Nothing is shared until you do.")
        old = {"sharing": c.telemetry.consent + (f" ({c.telemetry.share})" if c.telemetry.share else "")} if c.telemetry.consent else {}

        def save():
            container.set_telemetry_consent(answer != "no", public=answer == "yes")
            if answer != "no":
                container.send_telemetry_in_background(container.settings())
            return "Saved. Nothing will be shared." if answer == "no" else "Saved. Records of tickets that finish from now on are shared."
        return old, {"sharing": answer}, save
    raise ValueError("This step has nothing to save here. Use its buttons.")


def _ticked(container, form, options, taken: set[str]) -> list[dict]:
    """The suggested repos the person ticked (`near_N` is the folder, `near_forge_N` its source control), each checked."""
    out = []
    for field_name in sorted(k for k in form if k.startswith("near_") and not k.startswith("near_forge_")):
        path = str(form[field_name])
        found = container.check_folder(path)
        if not found["ok"]:
            raise ValueError(found["message"])
        repo = found["repo"]
        name, n = repo["name"], 2
        while name in taken:
            name, n = f"{repo['name']}-{n}", n + 1
        taken.add(name)
        forge = str(form.get("near_forge_" + field_name.removeprefix("near_"), "")).strip()
        if forge not in options:
            raise ValueError(f"Choose the source control for {name}. A repo is never saved with none.")
        gitlab_host = repo["host"] if forge == "gitlab" and repo["host"] != "gitlab.com" else ""
        out.append({"name": name, "path": repo["path"], "remote": repo["remote"], "forge": forge, "host": gitlab_host})
    return out


def _plan_repos(container, c, form):
    options = container.source_control_options()
    existing = {r.name: r for r in c.repos}
    edits: dict[str, tuple[str, str, str]] = {}
    for name, r in existing.items():
        forge = str(form.get(f"forge_{name}", "")).strip()
        if not forge:
            if not r.forge:
                raise ValueError(f"Choose the source control for {name}. A repo is never saved with none.")
            continue
        if forge not in options:
            raise ValueError(f"{forge!r} is not an option. Choose one of: {', '.join(options)}.")
        edits[name] = (forge, str(form.get(f"host_{name}", "")).strip(), str(form.get(f"remote_{name}", "")).strip())
    new_name, new_path = str(form.get("new_name", "")).strip(), str(form.get("new_path", "")).strip()
    new_forge = str(form.get("new_forge", "")).strip()
    new_remote = str(form.get("new_remote", "")).strip()
    if new_name and not new_path:
        raise ValueError("Give the repo's folder on this machine.")
    folder = absolute(new_path)
    missing = f"There is no folder at {folder}. Press Browse, or search for the repo by name."
    if new_path and not new_name:  # a folder is enough: its name, remote and source control are read from it
        if not os.path.isdir(folder):
            raise ValueError(missing)
        found = container.check_folder(new_path)
        repo = found["repo"] if found["ok"] else {}
        base = repo.get("name") or re.sub(r"[^a-z0-9._-]+", "-", os.path.basename(folder).lower()).strip("-._") or "repo"
        new_name, n = base, 2
        while new_name in existing:
            new_name, n = f"{base}-{n}", n + 1
        new_remote = new_remote or repo.get("remote", "")
        host = repo.get("host", "")
        guess = "github" if host == "github.com" else "gitlab" if "gitlab" in host else ""
        new_forge = new_forge or (guess if guess in options else "")
    if new_name:
        if new_forge not in options:
            raise ValueError(f"Choose the source control for {new_name}. A repo is never saved with none.")
    if new_name and not os.path.isdir(folder):
        raise ValueError(missing)
    nearby = _ticked(container, form, options, set(existing) | ({new_name} if new_name else set()))
    if not existing and not new_name:
        raise ValueError("Give the folder of a repo to link.")
    old = {f"{n} source control": existing[n].forge for n, e in edits.items() if existing[n].forge and e[0] != existing[n].forge}
    new = {f"{n} source control": e[0] for n, e in edits.items() if f"{n} source control" in old}

    def save():
        cfg = container.config()
        for name, (forge, host, remote) in edits.items():
            cfg.set_repo_forge(name, forge, host, remote)
        if new_name:
            cfg.add_repo(new_name, new_path, new_remote, forge=new_forge,
                         host=str(form.get("new_host", "")).strip())
        for repo in nearby:
            cfg.add_repo(repo["name"], repo["path"], repo["remote"], forge=repo["forge"], host=repo["host"])
        container.save_config(cfg)
        return "Saved."
    return old, new, save
