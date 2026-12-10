"""Choosing and trying the command that starts the app: the candidates found in the repo, and what trying one showed."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from pathlib import Path

from pokepod.entrypoints.web.viewmodels.base import ViewModel

MAX_PICTURE = 1_500_000  # bytes: a bigger screenshot is left out of the page


def picture(path: str) -> str:
    """The screenshot as a data address the page can show, or "" when there is none or it is too big."""
    try:
        data = Path(path).read_bytes() if path else b""
    except OSError:
        return ""
    return "data:image/png;base64," + base64.b64encode(data).decode() if 0 < len(data) <= MAX_PICTURE else ""


@dataclass
class AppSetupViewModel(ViewModel):
    template = "app_setup.html"
    active = "settings"
    repo: str = ""
    candidates: list = field(default_factory=list)
    saved: str = ""
    saved_url: str = ""
    off: bool = False
    command: str = ""  # what was tried or typed
    url: str = ""
    result: dict = field(default_factory=dict)  # what trying `command` showed: ok, message, tail, screenshot (as picture)
    message: str = ""

    @classmethod
    def load(cls, container, command: str = "", url: str = "", result: dict | None = None,
             message: str = "") -> "AppSetupViewModel":
        choices = container.app_choices()
        shown = dict(result or {})
        if shown:
            shown["picture"] = picture(shown.get("screenshot", ""))
        return cls(repo=choices["repo"], candidates=choices["candidates"], saved=choices["saved"], saved_url=choices["url"],
                   off=choices["off"], command=command, url=url, result=shown, message=message)
