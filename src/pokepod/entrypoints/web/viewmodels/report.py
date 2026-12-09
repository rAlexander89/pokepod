"""The Report a problem page: what the person wrote, and the GitHub issue it would open."""

from __future__ import annotations

import platform
from dataclasses import dataclass, field

from pokepod.domain.execution import run_output
from pokepod.domain.workspace import problem_report
from pokepod.entrypoints.web.viewmodels.base import ViewModel
from pokepod.entrypoints.web.viewmodels.run_output import secrets


def local_path(value: str) -> str:
    """A page of this app to link back to, or nothing: never an address on another site."""
    return value if value.startswith("/") and not value.startswith("//") and "\\" not in value else ""


@dataclass
class ReportViewModel(ViewModel):
    template = "report.html"
    active = ""
    what: str = ""
    expected: str = ""
    detail: str = ""
    back: str = ""
    issue: dict = field(default_factory=dict)  # problem_report.build: ready, title, body, url, cut
    setup: str = ""
    issues_url: str = f"https://github.com/{problem_report.REPO}/issues"

    @classmethod
    def load(cls, container, what: str = "", expected: str = "", detail: str = "", back: str = "") -> "ReportViewModel":
        version, plugins = container.install_facts()
        setup = problem_report.diagnostics(version, platform.python_version(), f"{platform.system()} {platform.release()}", plugins)
        # tokens first, then emails and home folders: the form shows what the issue will say, never more
        what, expected, detail = (problem_report.scrub(run_output.redact(t[:20000], secrets())) for t in (what, expected, detail))
        return cls(what=what, expected=expected, detail=detail, back=local_path(back), setup=setup,
                   issue=problem_report.build(what, expected, detail, setup))
