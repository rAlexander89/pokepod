"""The ticket page's output panel: one run of one ticket as a timeline, followed while it is going.

Everything is keyed by the ticket and the run's folder, never by "the run that is going": several tickets run at once.
The run's own stream already holds each `run_command` call and each refusal (#33), so the panel shows those from the
stream and leaves the ticket's notes to History.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from pokepod.domain.execution import run_output
from pokepod.entrypoints.web import activity
from pokepod.entrypoints.web.pipeline import role_name, stage_name
from pokepod.entrypoints.web.viewmodels.base import ViewModel

QUIET_LIMIT = 600  # a run this process did not start counts as going while its output grew in the last ten minutes
STDERR_LINES = 40
STDERR_BYTES = 16_000


def secrets() -> tuple[str, ...]:
    return run_output.secret_values(os.environ)


@dataclass
class _Run:
    run_id: str
    role: str
    stage: str
    when: str
    state: str  # "running", "ok", "failed", "timed out" or "no result recorded"
    size: int = 0
    browser: bool = False  # the run made a browser check

    @property
    def tone(self) -> str:
        return {"running": "active", "ok": "good", "failed": "bad", "timed out": "bad"}.get(self.state, "neutral")

    @property
    def label(self) -> str:
        on = f"on {stage_name(self.stage)}" if self.stage else ""
        return " · ".join(p for p in (role_name(self.role), on, self.when, self.state) if p)


def _runs(container, key: str, files) -> list[_Run]:
    """The ticket's runs, newest first, each with how it ended. A run in progress has a folder and no record yet."""
    folders = files.runs(key)
    with container.session() as s:
        records = {Path(r.output_path).parent.name: r for r in s.agent_runs.runs_for(key)}
    jobs = [j for j in activity.jobs() if j["ticket"] == key]
    now = container.clock()
    out, seen_roles = [], set()
    for folder in folders:
        newest_of_role = folder.role not in seen_roles
        seen_roles.add(folder.role)
        record = records.get(folder.run_id)
        if record is not None:
            state = "timed out" if record.timed_out else "ok" if record.exit_code == 0 else "failed"
        elif jobs:  # this process is running something on the ticket: it is that role's folder made since it started
            mine = any(j["role"] == folder.role and folder.started_at >= int(j["started_at"]) - 5 for j in jobs)
            state = "running" if mine and newest_of_role else "no result recorded"
        else:  # started elsewhere (the command line), or cut off
            quiet = now - folder.changed_at
            state = "running" if folder is folders[0] and quiet < QUIET_LIMIT and not _has_result(files, key, folder.run_id) \
                else "no result recorded"
        out.append(_Run(folder.run_id, folder.role, record.stage if record else "",
                        time.strftime("%b %d %H:%M", time.localtime(folder.started_at)), state, folder.size,
                        files.browser_file(key, folder.run_id, "report.json") is not None))
    return out


def _expecting(key: str, runs: list) -> bool:
    """An agent is on this ticket and has not made its run folder yet."""
    return any(j["ticket"] == key for j in activity.jobs()) and not any(r.state == "running" for r in runs)


def changes(container, key: str) -> dict:
    """What the live stream watches: it tells the page to read again only when this differs."""
    runs = _runs(container, key, container.run_output())
    watched = [r for i, r in enumerate(runs) if i == 0 or r.state == "running"]
    return {"expecting": _expecting(key, runs), "runs": [[r.run_id, r.state, r.size] for r in watched]}


def _has_result(files, key: str, run_id: str) -> bool:
    page = files.read(key, run_id, finished=True)
    return bool(page) and any(e["kind"] == "final" for e in run_output.parse(page.lines[-3:]))


def _stderr_tail(files, key: str, run: _Run) -> str:
    if run.state not in ("failed", "timed out"):
        return ""
    page = files.read(key, run.run_id, name="stderr.log", finished=True)
    if page is None:
        return ""
    text = run_output.redact("\n".join(line or "" for _, line in page.lines), secrets())
    return "\n".join(text.splitlines()[-STDERR_LINES:])[-STDERR_BYTES:].strip()


@dataclass
class RunOutputViewModel(ViewModel):
    """The panel. Its templates read it as `output`, so the ticket page can include it."""
    template = "_run_output.html"
    key: str = ""
    runs: list = field(default_factory=list)
    run: _Run | None = None
    items: list = field(default_factory=list)
    start: int = 0
    end: int = 0
    pinned: bool = False  # the person picked an earlier run: do not jump to a newer one
    expecting: bool = False  # an agent is on this ticket but has not made its run folder yet
    stderr: str = ""

    @property
    def live(self) -> bool:
        return self.run is not None and self.run.state == "running"

    @property
    def latest(self) -> str:
        return self.runs[0].run_id if self.runs else ""

    def bindings(self) -> dict:
        return {"output": self, "vm": self}

    @classmethod
    def load(cls, container, key: str, run_id: str = "") -> "RunOutputViewModel":
        files = container.run_output()
        runs = _runs(container, key, files)
        chosen = next((r for r in runs if r.run_id == run_id), None)
        run = chosen or (runs[0] if runs else None)
        vm = cls(key=key, runs=runs, run=run, pinned=chosen is not None and chosen is not runs[0],
                 expecting=_expecting(key, runs))
        if run is not None:
            page = files.read(key, run.run_id, finished=run.state != "running")
            if page is not None:
                vm.items = run_output.parse(page.lines, secrets())
                vm.start, vm.end = page.start, page.end
            vm.stderr = _stderr_tail(files, key, run)
        return vm


@dataclass
class RunEventsViewModel(ViewModel):
    """Some of a run's events, for the page to add above or below what it has."""
    template = "_run_events.html"
    items: list = field(default_factory=list)

    @staticmethod
    def chunk(container, key: str, run_id: str, after: int | None = None, before: int | None = None) -> dict | None:
        """What the page fetches: the events after (or before) an offset, and how the run stands. None: no such run."""
        from pokepod.entrypoints.web.rendering import render_to_string
        files = container.run_output()
        runs = _runs(container, key, files)  # the state first: once it says finished, the read below is complete
        run = next((r for r in runs if r.run_id == run_id), None)
        if run is None:
            return None
        live = run.state == "running"
        page = files.read(key, run_id, after=after, before=before, finished=not live)
        items = run_output.parse(page.lines, secrets()) if page else []
        out = {"expecting": _expecting(key, runs), "html": render_to_string(RunEventsViewModel(items=items)) if items else "",
               "start": page.start if page else 0, "end": page.end if page else (after or 0),
               "more": bool(page and page.more), "live": live, "latest": runs[0].run_id}
        if not live:
            vm = RunOutputViewModel(key=key, runs=runs, run=run, stderr=_stderr_tail(files, key, run))
            out["head"] = render_to_string(_Part(template="_run_output_head.html", output=vm))
            out["foot"] = render_to_string(_Part(template="_run_output_foot.html", output=vm))
        return out


@dataclass
class _Part(ViewModel):
    template: str = ""
    output: RunOutputViewModel | None = None

    def bindings(self) -> dict:
        return {"output": self.output, "vm": self}


def raw_lines(container, key: str, run_id: str, name: str, tail: bool = False):
    """A run's file as text, redacted line by line: all of it, or its last window. None: no such file."""
    files = container.run_output()
    path = files.path(key, run_id, name)
    if path is None:
        return None
    hidden = secrets()
    if tail or name == "stderr.log":
        page = files.read(key, run_id, name=name, finished=True)
        return iter([run_output.redact("\n".join(line for _, line in page.lines if line is not None), hidden)])

    def whole():
        with path.open("rb") as f:
            for line in f:
                yield run_output.redact(line.decode(errors="replace"), hidden)

    return whole()
