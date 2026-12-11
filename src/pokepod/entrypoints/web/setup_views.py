"""Routes for the setup stepper. Nothing here opens a board session: the Container's setup service does the work."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.datastructures import FormData

from pokepod.entrypoints.web.forms import posted_form
from pokepod.application.workspace.claude_access import NotAllowed
from pokepod.bootstrap import Container
from pokepod.domain.workspace import setup_steps as steps
from pokepod.entrypoints.web import guard
from pokepod.entrypoints.web.rendering import render
from pokepod.entrypoints.web.viewmodels.setup import SetupSave, SetupViewModel, _next


def _to(step: str, msg: str = "") -> RedirectResponse:
    return RedirectResponse(f"/setup/{step}" + (f"?msg={quote(msg)}" if msg else ""), status_code=303)


def mount_setup(app: FastAPI, container: Container) -> None:
    service = container.setup_service

    def known(step: str) -> str:
        if step not in steps.IDS:
            from fastapi import HTTPException
            raise HTTPException(404, "no such setup step")
        return step

    @app.get("/setup", response_class=HTMLResponse)
    def setup_start(fresh: str = ""):
        """Resume at the first step still open. After a reinstall `?fresh=1` goes along, so the page clears the browser's notes."""
        container.claude_access().apply_default()  # a new install that can run Claude Code turns it on (issue 130)
        step = service().snapshot()["resume"]
        return RedirectResponse(f"/setup/{step}" + ("?fresh=1" if fresh == "1" else ""), status_code=303)

    # --- the folder picker on the repo step ---

    def here_only(request: Request) -> None:
        """These GETs name folders on this machine, so another website may not even ask (the Host check covers the rest)."""
        from fastapi import HTTPException
        h = request.headers
        if guard.from_elsewhere("POST", h.get("host", ""), h.get("origin"), h.get("sec-fetch-site")):
            raise HTTPException(403, "Refused: this request came from another website.")

    @app.get("/setup/repos/folders", dependencies=[Depends(here_only)])
    def repo_step_folders(path: str = ""):
        try:
            return container.list_folders(path[:1000])
        except ValueError as e:
            return JSONResponse({"message": str(e)}, status_code=403)

    @app.get("/setup/repos/find", dependencies=[Depends(here_only)])
    def repo_step_find(q: str = ""):
        return container.find_repo_folders(q[:80])

    @app.get("/setup/repos/check", dependencies=[Depends(here_only)])
    def repo_step_check(path: str = ""):
        return container.check_folder(path[:1000])

    @app.get("/setup/{step}", response_class=HTMLResponse)
    def setup_step(request: Request, step: str, msg: str = ""):
        from pokepod.entrypoints.web.resolve_views import notes
        if step == "machine":
            container.claude_access().apply_default()
        return render(request, SetupViewModel.load(container, known(step), msg[:300], note=notes(request)))

    @app.post("/setup/run-again")
    def setup_again():
        """Run every check again, so a saved value that stopped working shows as needing attention."""
        service().reopen()
        service().check_all()
        return _to(steps.IDS[0], "Checked again. Steps whose saved value stopped working now need attention.")

    @app.post("/setup/finish")
    def setup_finish():
        service().finish()
        return RedirectResponse("/agents", status_code=303)

    @app.post("/setup/dismiss")
    def setup_dismiss(request: Request):
        service().dismiss()
        back = request.headers.get("referer", "")
        return RedirectResponse(back if back.startswith(str(request.base_url)) else "/settings#setup", status_code=303)

    @app.post("/setup/machine/enable-claude-code")
    def setup_enable_claude_code():
        """The Enable button: allowed, installed, signed in and off becomes on. One setting changes; the check runs again."""
        try:
            container.claude_access().enable()
        except NotAllowed as e:
            return _to("machine", str(e))
        result = service().check("machine")
        said = "Claude Code access is on." if result is None or result.ok else "Claude Code access is on. The check still found: " + result.message
        return _to("machine", said)

    @app.post("/setup/{step}/test", response_class=HTMLResponse)
    def setup_test(request: Request, step: str):
        result = service().check(known(step))
        shown = None if result is None else {"ok": result.ok, "message": result.message, "lines": list(result.lines)}
        return render(request, SetupViewModel.load(container, step, result=shown))

    @app.post("/setup/{step}/save", response_class=HTMLResponse)
    def setup_save(request: Request, step: str, posted: FormData = Depends(posted_form)):
        form = {k: str(v) for k, v in posted.items()}
        service().begin()  # before anything is saved, so a new install's defaults are not mistaken for choices
        message, failed, confirm = SetupSave.run(container, known(step), form, form.get("confirm") == "yes")
        if failed or confirm:
            return render(request, SetupViewModel.load(container, step, message, failed, confirm=confirm))
        if step == "jira":  # the board is read before the page moves on: Next is the person's, once they have seen the result
            result = service().check("jira")
            shown = {"ok": result.ok, "message": result.message, "lines": list(result.lines)}
            return render(request, SetupViewModel.load(container, step, message, result=shown))
        service().confirm(step) if step in ("machine", "commands", "automation") else None
        return _to(_next(step), message)

    @app.post("/setup/{step}/skip")
    def setup_skip(step: str):
        service().skip(known(step))
        return _to(_next(step), "Left for now. It stays on the list until it is done.")

    @app.post("/setup/{step}/confirm")
    def setup_confirm(step: str):
        """Accept the step as it is: nothing to change, and the person has looked."""
        service().confirm(known(step))
        return _to(_next(step))
