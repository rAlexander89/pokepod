"""The actions that can take more than a moment, in one list (#154).

Every POST route is in SLOW or in QUICK; a test fails for one that is in neither, so a new button cannot ship without
someone deciding whether it needs a loading state. For a slow one the page disables the pressed button and its neighbours,
says what is happening with a timer, and offers Cancel past the expected time (templates/_busy.html). The server notes
which of them are running, so a page opened again says "still running" and a cancelled wait can say truthfully whether
the work goes on.
"""

from __future__ import annotations

import itertools
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Slow:
    verb: str  # on the button
    doing: str  # the line under it
    seconds: int  # how long it usually takes; past this the page says so and offers Cancel


def _s(verb: str, doing: str, seconds: int) -> Slow:
    return Slow(verb, doing, seconds)


_BOARD = _s("Reading the board…", "Connecting to Jira and reading your tickets.", 60)
_APP = _s("Starting the app…", "Starting the app and opening it in a browser.", 60)
_JIRA = _s("Talking to Jira…", "Waiting for Jira.", 30)
_START = _s("Starting…", "Getting the run ready.", 10)

SLOW: dict[str, Slow] = {
    "/setup/machine/test": _s("Checking this machine…", "Checking git, your Claude login, the browser and gh.", 20),
    "/setup/jira/test": _BOARD,
    "/setup/jira/save": _BOARD,
    "/setup/repos/test": _s("Testing the repo…", "Reading each linked repo with git.", 10),
    "/setup/apps/test": _s("Starting the app…", "Starting each saved app and fetching its page.", 60),
    "/setup/{step}/test": _s("Checking…", "Running this step's check.", 15),
    "/setup/run-again": _s("Checking…", "Running all the steps' checks again.", 90),
    "/setup/machine/enable-claude-code": _s("Turning it on…", "Turning access on and checking this machine.", 20),
    "/resolve/run": _s("Running the fix…", "Running the fix, then checking again.", 60),
    "/resolve/check": _s("Checking…", "Running the check again.", 20),
    "/resolve/suggest": _s("Looking again…", "Looking again with what you said. This can ask a model.", 60),
    "/links/check": _s("Checking…", "Checking each linked repo and board.", 30),
    "/links/board": _JIRA,
    "/settings/app/try": _APP,
    "/settings/apps/try": _APP,
    "/settings/apps/try-all": _s("Starting the app…", "Starting each way the repo offers until one renders.", 180),
    "/settings/apps/switch": _APP,
    "/settings/apps/env-check": _s("Checking…", "Starting the gateway the way an agent run does.", 20),
    "/settings/updates/check": _s("Checking…", "Asking GitHub for the latest release.", 10),
    "/settings/updates/run": _s("Starting the update…", "Waiting for background work to stop.", 30),
    "/settings/reinstall": _s("Reinstalling…", "Backing up and rebuilding Pokepod's data.", 60),
    "/settings/claude-code": _s("Saving…", "Asking Claude Code where it stands.", 10),
    "/evals/share": _s("Sharing…", "Sending the results.", 15),
    "/evals/paired/new": _START,
    "/evals/paired/{pair_id}/adopt": _START,
    "/board/outbox/{item_id}/retry": _JIRA,
    "/board/hopper/to-sprint": _JIRA,
    "/board/item/{key}/to-sprint": _JIRA,
    "/agents/jira/sync": _s("Syncing…", "Starting the read of your Jira tickets.", 10),
    "/agents/jira/send": _s("Sending…", "Starting the send to Jira.", 10),
    "/agents/tick": _START,
    "/agents/run/{key}": _START,
    "/agents/pokerun/{key}": _START,
    "/agents/publish/{key}": _START,
    "/agents/refresh/{key}": _START,
    "/sprints/ticket/{key}/rerun/qa": _START,
    "/sprints/ticket/{key}/plan/run": _START,
    "/sprints/ticket/{key}/predict": _START,
    "/sprints/ticket/{key}/pr-reply": _s("Sending…", "Sending your reply to GitHub.", 15),
    "/sprints/ticket/{key}/flag/rerun-pokerun": _START,
    "/sprints/ticket/{key}/pokerun/approve": _START,
    "/sprints/ticket/{key}/plan/approve": _START,
    "/sprints/ticket/{key}/send-back": _START,
    "/runs": _START,
    "/runs/{run_id}/decision": _START,
    "/notices/{notice_id}/retry": _s("Trying again…", "Trying that again.", 30),
    "/settings/memory/reindex": _s("Rebuilding…", "Reading all the records again.", 30),
    "/settings/memory/record/{record_id}/suggest": _s("Thinking…", "Asking for a suggestion.", 30),
    "/pr-reviews/{draft_id}": _s("Sending…", "Posting your review to GitHub.", 20),
}

QUICK = frozenset({
    "/agents/pause", "/agents/resume", "/agents/retarget/{key}", "/evals/paired/settings", "/evals/paired/{pair_id}/verdict",
    "/links/board/remove", "/links/repo", "/links/repo/commits", "/links/repo/remove", "/notices/{notice_id}/dismiss",
    "/notices/dismiss-all", "/resolve/skip", "/settings/app/save", "/settings/app/skip", "/settings/apps/files",
    "/settings/apps/leftovers", "/settings/apps/remove", "/settings/apps/save", "/settings/apps/scout",
    "/settings/apps/scout/file", "/settings/apps/scout/note", "/settings/apps/scout/settings", "/settings/apps/skip",
    "/settings/automation", "/settings/commands", "/settings/commands/preset", "/settings/concurrency", "/settings/intake",
    "/settings/memory/apply", "/settings/memory/delete-all", "/settings/memory/record/{record_id}/delete",
    "/settings/memory/record/{record_id}/edit", "/settings/memory/save", "/settings/pokerun", "/settings/polling",
    "/settings/prediction", "/settings/project", "/settings/save", "/settings/stale-after", "/settings/updates/daily",
    "/setup/{step}/confirm", "/setup/{step}/save", "/setup/{step}/skip", "/setup/dismiss", "/setup/finish",
    "/sprints/ticket/{key}/adopt", "/sprints/ticket/{key}/answer", "/sprints/ticket/{key}/app",
    "/sprints/ticket/{key}/flag/clear", "/sprints/ticket/{key}/flag/done", "/sprints/ticket/{key}/intake/both",
    "/sprints/ticket/{key}/perf-review", "/sprints/ticket/{key}/plan/changes", "/sprints/ticket/{key}/pokerun/edit",
    "/sprints/ticket/{key}/pokerun/send-back", "/sprints/ticket/{key}/proposed-pr/edit", "/telemetry",
    "/agents-admin/create", "/agents-admin/{agent_id}", "/pr-reviews/check", "/pr-reviews/cost-seen",
    "/links/repo/labels", "/links/repo/run-commands", "/sprints/ticket/{key}/repo",
    "/settings/work-checks", "/board/ticket/{rest:path}", "/api/v1/items/{key}/transition",
    "/api/v1/notifications/{notice_id}/acknowledge",
    "/webhooks/jira", "/webhooks/jira/{token}", "/webhooks/github",
})


def _regex(pattern: str) -> str:
    return "^" + re.sub(r"\\\{[a-z_]+\\\}", "[^/]+", re.escape(pattern)) + "$"


# the exact paths first, so "/setup/jira/test" wins over "/setup/{step}/test"
_ORDERED = sorted(SLOW, key=lambda p: (p.count("{"), -len(p)))


def match(path: str) -> Slow | None:
    return next((SLOW[p] for p in _ORDERED if re.match(_regex(p), path)), None)


def for_the_page() -> list[list]:
    """What the page script needs to know a slow form when it sees one."""
    return [[_regex(p), SLOW[p].verb, SLOW[p].doing, SLOW[p].seconds] for p in _ORDERED]


def home_of(path: str) -> str:
    """The page an address belongs to: a press made on the answer to an earlier press is still on that page."""
    path = urlsplit(path).path
    setup = re.match(r"^/setup/([a-z_]+)(/|$)", path)
    if setup:
        return f"/setup/{setup[1]}"
    for page in ("/settings/apps", "/settings/app", "/links"):
        if path == page or path.startswith(page + "/"):
            return page
    return path


class Running:
    """The slow actions at work now, in memory: they end with the process that runs them."""

    def __init__(self, clock=time.monotonic):
        self._clock, self._lock, self._ids = clock, threading.Lock(), itertools.count(1)
        self._now: dict[int, tuple[str, Slow, float]] = {}

    def start(self, page: str, action: Slow) -> int:
        with self._lock:
            token = next(self._ids)
            self._now[token] = (page, action, self._clock())
            return token

    def end(self, token: int) -> None:
        with self._lock:
            self._now.pop(token, None)

    def on(self, page: str) -> list[dict]:
        with self._lock:
            return [{"verb": a.verb, "doing": a.doing, "seconds": a.seconds, "elapsed": int(self._clock() - since)}
                    for p, a, since in self._now.values() if p == page]
