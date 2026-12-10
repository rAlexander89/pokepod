"""Routes for the Settings page. The boxes come from the plugins; the core only draws them and hands the values back."""

from __future__ import annotations

import json
import time
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import FormData

from pokepod.entrypoints.web.forms import posted_form
from pokepod.application.workspace.claude_access import NotAllowed
from pokepod.bootstrap import Container
from pokepod.domain.shared.concurrency import ROLES
from pokepod.domain.workspace.config import ConfigError
from pokepod.entrypoints.web.rendering import render
from pokepod.entrypoints.web.viewmodels import polling
from pokepod.entrypoints.web.viewmodels.app_setup import AppSetupViewModel
from pokepod.entrypoints.web.viewmodels.prediction import PredictionsViewModel, TelemetryViewModel, export_records
from pokepod.entrypoints.web.viewmodels.settings import SettingsViewModel


def mount_settings(app: FastAPI, container: Container) -> None:
    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, msg: str = "", failed: int = 0, commands_role: str = "", commands_add: str = ""):
        return render(request, SettingsViewModel.load(container, msg[:300], bool(failed), commands_role[:40],
                                                      commands_add))

    @app.post("/settings/claude-code")
    def save_claude_code_access(request: Request, form: FormData = Depends(posted_form)):
        on = form.get("enabled") == "yes"
        try:
            container.set_claude_code_access(on)  # the same call `pokepod model set` makes
        except NotAllowed as e:  # the operator of this machine said no: the page says who can change that
            return RedirectResponse(f"/settings?msg={quote(str(e))}&failed=1", status_code=303)
        msg = "Claude Code access is on. Agents can run." if on else "Claude Code access is off. Agents will not run."
        return RedirectResponse(f"/settings?msg={quote(msg)}", status_code=303)

    @app.post("/settings/polling")
    def save_polling(request: Request, form: FormData = Depends(posted_form)):
        msg = polling.change(container, str(form.get("name", "")), minutes=str(form.get("minutes", "")),
                             on=form.get("on") == "yes", run=form.get("run") == "yes")
        return RedirectResponse(f"/settings?msg={quote(msg)}#polling", status_code=303)

    @app.post("/settings/stale-after")
    def save_stale_after(request: Request, form: FormData = Depends(posted_form)):
        hours = str(form.get("hours", ""))
        if hours.isdigit():
            container.set_stale_after(int(hours))
        return RedirectResponse(f"/settings?msg={quote('Saved.')}#polling", status_code=303)

    @app.post("/settings/intake")
    def save_intake(request: Request, form: FormData = Depends(posted_form)):
        on = form.get("enabled") == "yes"
        container.set_intake(on)
        msg = "Saved. New tickets are sorted before planning." if on else "Saved. Product and Staff plan every ticket."
        return RedirectResponse(f"/settings?msg={quote(msg)}#intake", status_code=303)

    @app.post("/settings/work-checks")
    def save_work_checks(request: Request, form: FormData = Depends(posted_form)):
        container.set_work_checks(form.get("qa_planner") == "yes", form.get("work_review") == "yes")
        return RedirectResponse(f"/settings?msg={quote('Saved.')}#work-checks", status_code=303)

    @app.post("/settings/prediction")
    def save_prediction(request: Request, form: FormData = Depends(posted_form)):
        on = form.get("enabled") == "yes"
        container.set_token_prediction(on, form.get("rotate") == "yes")
        msg = "Saved. Each finished plan gets a token prediction." if on else "Saved. No token predictions are made."
        return RedirectResponse(f"/settings?msg={quote(msg)}#prediction", status_code=303)

    @app.get("/settings/predictions", response_class=HTMLResponse)
    def predictions_page(request: Request):
        return render(request, PredictionsViewModel.load(container))

    @app.get("/settings/predictions.json")
    def download_predictions():
        body = json.dumps({"exported_at": int(time.time()), "records": export_records(container)}, indent=2)
        return Response(body, media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="pokepod-predictions.json"'})

    @app.get("/telemetry", response_class=HTMLResponse)
    def telemetry_page(request: Request, msg: str = ""):
        return render(request, TelemetryViewModel.load(container, msg[:200]))

    @app.post("/telemetry")
    def answer_telemetry(request: Request, form: FormData = Depends(posted_form)):
        answer = str(form.get("answer", ""))
        if answer not in ("yes", "private", "no"):
            return RedirectResponse("/telemetry", status_code=303)
        container.set_telemetry_consent(answer != "no", public=answer == "yes")
        # in the background and silent: get this copy's id, or end it, without making the person wait
        container.send_telemetry_in_background(container.settings())
        msg = {"yes": "Thank you. Records of tickets that finish from now on are shared and may be listed on pokepod.ai/data.",
               "private": "Thank you. Records of tickets that finish from now on are shared, and not listed publicly.",
               "no": "Nothing will be shared."}[answer]
        return RedirectResponse(f"/telemetry?msg={quote(msg)}", status_code=303)

    @app.post("/settings/project")
    def save_project_commands(request: Request, form: FormData = Depends(posted_form)):
        install, build = form.get("install_cmd"), form.get("build_cmd")  # a form without a field leaves it as it is
        container.set_project_commands(str(form.get("test_cmd", "")), str(form.get("app_cmd", "")), str(form.get("app_url", "")),
                                       None if install is None else str(install), None if build is None else str(build))
        return RedirectResponse(f"/settings?msg={quote('Saved. The next run uses these commands.')}#project", status_code=303)

    @app.get("/settings/app", response_class=HTMLResponse)
    def app_setup_page(request: Request):
        return render(request, AppSetupViewModel.load(container))

    @app.post("/settings/app/try", response_class=HTMLResponse)
    def try_app_command(request: Request, command: str = Form(""), app_cmd: str = Form(""), url: str = Form(""),
                        app_url: str = Form("")):
        """Start the command once, as agents will, and show what happened. Nothing is saved here."""
        command, url = (command or app_cmd).strip(), (url or app_url).strip()
        if not command:  # Settings' Try it with an empty box: try what Pokepod would guess
            found = container.app_choices()["candidates"]
            command = found[0]["command"] if found else ""
        if not command:
            return render(request, AppSetupViewModel.load(container, message="There is no command to try. Type one."))
        return render(request, AppSetupViewModel.load(container, command, url, container.prove_app(command, url)))

    @app.post("/settings/app/save")
    def save_app_command(request: Request, command: str = Form(""), url: str = Form("")):
        try:
            container.save_app(command, url)
        except ValueError as e:
            return render(request, AppSetupViewModel.load(container, command, url, message=str(e)))
        return RedirectResponse(f"/settings?msg={quote('Saved. Agents start the app with that command.')}#project", status_code=303)

    @app.post("/settings/app/skip")
    def skip_browser_checks():
        container.skip_browser_checks()
        return RedirectResponse(f"/settings?msg={quote('Saved. Browser checks are off for this repo.')}#project", status_code=303)

    @app.post("/settings/pokerun")
    def save_pokerun_approval(request: Request, form: FormData = Depends(posted_form)):
        on = form.get("approval") == "yes"
        container.set_pokerun_approval(on)
        msg = ("Saved. No PokeRun runs until you approve its plan." if on else
               "Saved. A PokeRun runs the configured test command without asking.")
        return RedirectResponse(f"/settings?msg={quote(msg)}#pokerun", status_code=303)

    @app.post("/settings/automation")
    def save_automation(request: Request, form: FormData = Depends(posted_form)):
        preset = str(form.get("preset", "manual"))
        steps = [str(x) for x in form.getlist("step")]
        if set(steps) != set(filter(None, str(form.get("shown", "")).split(","))):
            preset = "custom"  # the person ticked steps themselves: those are what is saved
        try:
            chosen = container.set_automation(preset, steps)
            msg, failed = ("Saved. Nothing starts by itself." if not chosen.on else
                           "Saved. The loop starts the automatic steps by itself."), 0
        except ConfigError as e:  # nothing is saved
            msg, failed = str(e), 1
        return RedirectResponse(f"/settings?msg={quote(msg[:300])}&failed={failed}#automation", status_code=303)

    @app.post("/settings/concurrency")
    def save_concurrency(request: Request, form: FormData = Depends(posted_form)):
        per_role = {r: str(form.get(f"role_{r}", "")).strip() for r in ROLES if str(form.get(f"role_{r}", "")).strip()}
        try:
            changed = container.set_concurrency(
                str(form.get("total", "1")).strip(), per_role, [str(n) for n in form.getlist("safe_repo")],
                str(form.get("base_port", "")).strip())
            msg, failed = " ".join(["Saved. The next pass uses it."] + changed), 0
        except ConfigError as e:  # nothing is saved
            msg, failed = str(e), 1
        return RedirectResponse(f"/settings?msg={quote(msg[:300])}&failed={failed}", status_code=303)
    def _back(message: str, failed: bool = False):
        return RedirectResponse(f"/settings?msg={quote(message[:300])}&failed={int(failed)}#agent-commands", status_code=303)

    @app.post("/settings/commands")
    def save_agent_commands(request: Request, form: FormData = Depends(posted_form)):
        role = str(form.get("role", ""))
        if form.get("added") and form.get("confirm") != "yes":  # a command a flag asked for is saved only once it is ticked
            return _back(f"Not saved: tick the box to allow {role} to run {form.get('added')}.", True)
        try:
            container.set_agent_commands(role, str(form.get("patterns", "")))
        except ConfigError as e:  # a role that may never have a shell, or a pattern that could never run: nothing is saved
            return _back(str(e), True)
        return _back(f"Saved the commands allowed for {role}. The next run uses them.")

    @app.post("/settings/commands/preset")
    def add_agent_commands_preset(request: Request, form: FormData = Depends(posted_form)):
        role, preset = str(form.get("role", "")), str(form.get("preset", ""))
        try:
            added = container.add_command_preset(role, preset)
        except ConfigError as e:
            return _back(str(e), True)
        return _back(f"Added {added} command{'s' if added != 1 else ''} to {role}.")

    @app.post("/settings/save")
    def save_settings(request: Request, form: FormData = Depends(posted_form)):
        box = next((b for b in container.plugins.registry.settings_boxes if b.key == form.get("box")), None)
        if box is None:
            return RedirectResponse(f"/settings?failed=1&msg={quote('that settings box does not exist')}", status_code=303)
        values = {f.name: str(form.get(f.name, "")) for f in box.fields}  # only the fields the box declared
        try:
            message = box.save(values) or "Saved."
            failed = 0
        except Exception as e:  # a refusal from the plugin: show why, keep nothing
            message, failed = str(e) or "Not saved.", 1
        return RedirectResponse(f"/settings?msg={quote(message[:300])}&failed={failed}", status_code=303)
