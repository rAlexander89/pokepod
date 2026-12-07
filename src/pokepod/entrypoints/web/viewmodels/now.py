"""The dashboard's "Now": who is working on what, what the next pass would do, the header line and the Agents panel."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from pokepod.entrypoints.web.viewmodels.base import ViewModel
from pokepod.entrypoints.web.viewmodels.pipeline import AGENTS
from pokepod.entrypoints.web.viewmodels.status import agent_runs_now, humanize, role_name, role_title, since_text, started_text

PASS_LABELS = ("one pass", "auto pass")
_FACE = {role: (initials, tone) for role, initials, _, tone in AGENTS}
_FACE["pr_agent"] = ("PA", "blue")
SHOWN_NEXT = 3


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


@dataclass
class NowViewModel(ViewModel):
    template = "_now.html"
    lines: list = field(default_factory=list)  # one per job: {key, who, initials, tone, since}; key "" is not an agent
    note: str = ""  # idle, or paused, in words
    upcoming: list = field(default_factory=list)  # [{key, role}]: what the next pass picks up
    more: int = 0
    headline: str = ""  # the line under the greeting
    needs: int = 0
    crew: list = field(default_factory=list)  # [{initials, name, tone, keys}]
    crew_status: str = "idle"
    crew_note: str = ""

    @classmethod
    def build(cls, *, jobs: list, now: float, paused_since: float | None = None, access: bool = True,
              auto_run: bool = True, has_repo: bool = True, actions: list | None = None, needs: int = 0,
              agents_off: int = 0, blocked: int = 0) -> "NowViewModel":
        """`actions` is the pass planner's dry run, None when it could not be worked out."""
        runs = agent_runs_now(jobs)
        lines = [{"key": r["key"], "who": role_title(r["role"]), "initials": _FACE.get(r["role"], ("AG", "blue"))[0],
                  "tone": _FACE.get(r["role"], ("AG", "blue"))[1], "since": since_text(r["started_at"], now)} for r in runs]
        for j in jobs:
            if j.get("kind") == "run" or agent_runs_now([j]) or (j["label"] in PASS_LABELS and runs):
                continue
            who = "A pass is starting" if j["label"] in PASS_LABELS else f"Running: {j['label']}"
            lines.append({"key": "", "who": who, "initials": "", "tone": "", "since": since_text(j.get("started_at"), now)})

        working = len(runs)
        upcoming: list = []
        more = 0
        note = ""
        if paused_since:
            note = f"Paused since {started_text(paused_since)}. Nothing new starts until you press Resume work."
        elif not lines:
            ready = [a for a in actions or [] if not a.get("skipped")]
            held = next((a for a in actions or [] if a.get("skipped")), None)
            if not has_repo:
                note = "Idle. Nothing will run: no repo is linked. Add one under Settings."
            elif not access:
                note = "Idle. Nothing will run: Claude Code access is off. Turn it on in Settings."
            elif actions is None:
                note = "Idle. The next pass could not be worked out: see the Activity log."
            elif ready:
                note = "Idle. Next pass picks up:" if auto_run else "Idle. Auto-run is off. Run a pass would pick up:"
                upcoming = [{"key": a["key"], "role": role_name(a["role"])} for a in ready[:SHOWN_NEXT]]
                more = len(ready) - len(upcoming)
            elif held:
                note = f"Idle. Nothing to do: {held['key']}: {humanize(held['skipped'])}"
            elif needs:
                note = f"Idle. Nothing to do: {_count(needs, 'ticket')} {'waits' if needs == 1 else 'wait'} for you."
            else:
                note = "Idle. Nothing to do: no ticket is waiting for an agent."

        if paused_since:
            headline = f"Paused since {started_text(paused_since)}" + (
                f", {_count(working, 'agent')} still working" if working else "")
        elif working:
            headline = f"{_count(working, 'agent')} working"
        elif not access:
            headline = "Claude Code access is off"
        else:
            headline = "Auto-run is on" if auto_run else "Auto-run is off"

        keys: dict = {}
        for r in runs:
            keys.setdefault(r["role"], []).append(r["key"])
        roster = [(role, initials, name, tone) for role, initials, name, tone in AGENTS]
        roster += [(role, _FACE.get(role, ("AG", "blue"))[0], role_title(role), _FACE.get(role, ("AG", "blue"))[1])
                   for role in keys if role not in {a[0] for a in AGENTS}]
        crew = [{"initials": initials, "name": name, "tone": tone, "keys": keys.get(role, [])}
                for role, initials, name, tone in roster]
        crew_status = (f"{working} working" if working else "paused" if paused_since else "busy" if lines else "idle")
        if needs:
            crew_note = f"{_count(needs, 'ticket')} waiting on you."
        elif agents_off:
            crew_note = f"{_count(agents_off, 'ticket')} waiting: agents are off."
        elif paused_since:
            crew_note = "Work is paused: nothing new starts."
        elif blocked:
            crew_note = f"{_count(blocked, 'ticket')} waiting for another ticket."
        else:
            crew_note = "Nothing is blocked."
        return cls(lines=lines, note=note, upcoming=upcoming, more=more, headline=headline, needs=needs, crew=crew,
                   crew_status=crew_status, crew_note=crew_note)

    @classmethod
    def load(cls, container, board) -> "NowViewModel":
        """From the board already loaded (its cards and the jobs in flight). The dry run is only asked for when the page
        is idle: that is the only time it is shown."""
        settings = container.settings()
        jobs = board.state.get("jobs") or []
        actions: list | None = []
        with container.session() as s:
            paused_since = s.pause.paused_since()
            if not jobs and not paused_since and settings.repos and settings.claude_code_access:
                try:
                    actions = s.passes(settings).plan(dry_run=True)
                except Exception:  # a repo that cannot be read must not take the page down
                    actions = None
        cards = [c for col in board.columns for c in col.tickets]
        return cls.build(
            jobs=jobs, now=time.time(), paused_since=paused_since, access=settings.claude_code_access,
            auto_run=settings.auto_run, has_repo=bool(settings.repos), actions=actions,
            needs=sum(1 for c in cards if c.needs_person), agents_off=board.waiting_with_agents_off,
            blocked=sum(1 for c in cards if c.idle and "to be finished" in c.idle["why"]))
