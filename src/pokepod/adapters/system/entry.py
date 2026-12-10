"""The command that starts this install, spelled so it runs from any shell (issue 130)."""

from __future__ import annotations

import os
import shutil
import sys
from typing import Callable

from pokepod.domain.workspace.commands import Entry, entry_from


def running_entry(*, executable: str = "", environ: dict | None = None, exists: Callable[[str], bool] = os.path.exists,
                  which: Callable[[str], str | None] = shutil.which) -> Entry:
    """The `pokepod` that sits beside the running Python (the install's own, whatever PATH says), else one on PATH given as
    an absolute path, else `python -m pokepod` with the running Python. POKEPOD_HOME and its kin go in front when set."""
    executable = executable or sys.executable
    environ = os.environ if environ is None else environ
    script = os.path.join(os.path.dirname(executable), "pokepod")
    if not exists(script):
        found = which("pokepod")
        script = os.path.abspath(found) if found else ""
    return entry_from(executable, entry_script=script, environ=dict(environ))
