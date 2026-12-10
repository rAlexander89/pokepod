"""The Apps page: the apps in the repo, what each takes to run, and trying one the way agents will start it."""

from __future__ import annotations

from dataclasses import dataclass, field

from pokepod.domain.workspace import app_registry
from pokepod.entrypoints.web.viewmodels.app_setup import picture
from pokepod.entrypoints.web.viewmodels.base import ViewModel


@dataclass
class AppsViewModel(ViewModel):
    template = "apps.html"
    active = "settings"
    repo: str = ""
    apps: list = field(default_factory=list)
    found: list = field(default_factory=list)  # apps in the repo that are not set up yet
    registered: bool = False  # false: the one command a repo always had, shown as the app "default"
    needs_setup: bool = False
    unset: bool = False  # several apps found and none set up, whether or not the person said "not now"
    candidate: str = ""  # an app a flag pointed at: its form opens
    tried: dict = field(default_factory=dict)  # the app that was tried, as the form held it, plus `result`
    message: str = ""
    info: str = ""  # what the last action did, when it went well
    needs: tuple = app_registry.NEEDS
    review: list = field(default_factory=list)  # saved apps whose command is not the one the repo's docs name
    scout_settings: dict = field(default_factory=dict)  # {attempts, model, agent}
    runtime: dict = field(default_factory=dict)  # leftover apps, who holds the fixed ports, the rule for the environment agents get
    env_rows: list = field(default_factory=list)  # the last "check what agents get": [{name, state}]
    env_dropped: list = field(default_factory=list)
    files: dict = field(default_factory=dict)  # untracked files ticket checkouts lack: {files, refused}; names only
    scout: list = field(default_factory=list)  # for each app: the scout's note, its progress, what it asks, the files to decide

    @classmethod
    def load(cls, container, tried: dict | None = None, message: str = "", candidate: str = "", info: str = "",
             env_rows: list | None = None) -> "AppsViewModel":
        view = container.apps_view()
        shown = dict(tried or {})
        if shown.get("result"):
            shown["result"] = {**shown["result"], "picture": picture(shown["result"].get("screenshot", ""))}
        return cls(repo=view["repo"], apps=view["apps"], found=view["found"], registered=view["registered"],
                   needs_setup=view["needs_setup"], unset=view["unset"], candidate=candidate[:40], tried=shown,
                   message=message, info=info, review=view.get("review", []), scout=container.scout_view() if view["repo"] else [],
                   scout_settings=container.scout_settings(), runtime=container.runtime_view(),
                   env_rows=env_rows or [], env_dropped=[r["name"] for r in env_rows or [] if r["state"] == "dropped"],
                   files=container.worktree_files_view() if view["repo"] else {})


def entry(form) -> dict:
    """An app as the form held it. Account fields are the NAMES of variables; the checks are in app_registry.app."""
    return {"name": str(form.get("name", "")).strip(), "root": form.get("root", ""), "command": form.get("command", ""),
            "url": form.get("url", ""), "route": form.get("route", ""), "notes": form.get("notes", ""),
            "email_env": form.get("email_env", ""), "password_env": form.get("password_env", ""),
            "needs": [n for n in form.getlist("needs") if n in app_registry.NEEDS] if hasattr(form, "getlist") else [],
            "untestable": form.get("untestable") == "yes", "reason": form.get("reason", ""),
            "profile_ok": str(form.get("profile_ok", "")).strip(), "timeout": str(form.get("timeout", "")).strip(),
            "login": {"how": str(form.get("login_how", "")).strip(), "path": form.get("login_path", ""),
                      "user_field": form.get("login_user", ""), "password_field": form.get("login_password", "")}}
