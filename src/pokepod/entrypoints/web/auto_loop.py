"""The loop that wakes the pipeline: every 15 seconds, or sooner when a webhook says something changed."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from pokepod.bootstrap import Container
from pokepod.entrypoints.web import activity


@dataclass
class Signals:
    wake: threading.Event = field(default_factory=threading.Event)  # a GitHub webhook: check now, not in 15s
    jira_changed: threading.Event = field(default_factory=threading.Event)  # a Jira webhook: read Jira now
    changed: threading.Event = field(default_factory=threading.Event)  # set after each cycle: the live pages re-read now


def run_cycle_steps(steps, log=activity.log) -> None:
    """Run each plugin's cycle step. A failing step is logged; the rest still run."""
    for step in steps:
        try:
            step()
        except Exception as e:
            log(f"a plugin's cycle step failed: {e}")


def start(container: Container, signals: Signals, interval: float = 15.0) -> threading.Thread:
    """Run the harness cycle in a background thread: start the next pass by itself when a ticket is ready,
    for example right after its flag clears."""

    def loop():
        while True:
            signals.wake.wait(interval)
            signals.wake.clear()
            try:
                settings = container.settings()
                jira_changed = signals.jira_changed.is_set()
                with container.session() as s:
                    waiting = s.cycle(settings, activity.Activity()).run_once(jira_changed=jira_changed)
                if jira_changed and not waiting:
                    signals.jira_changed.clear()  # the sync started; otherwise it stays set for the next cycle
            except Exception as e:  # never let the loop die
                activity.log(f"auto pass check failed: {e}")
            run_cycle_steps(container.plugins.registry.cycle_step_functions())
            signals.changed.set()

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    threading.Thread(target=watch_merges, args=(container, signals), name="merges", daemon=True).start()
    return thread


def watch_merges(container: Container, signals: Signals, wait=time.sleep, rounds: int = 0, log=activity.log) -> None:
    """Read pull requests for merges on a timer of its own: not held up by agent runs, pause or automation settings.
    After a failure (rate limit, signed out) it waits longer each time, up to half an hour. `rounds` 0 means for ever."""
    failures = done = 0
    wait(10)  # let the app finish starting
    while not rounds or done < rounds:
        try:
            found = container.check_merges()
            failures = 0
            for key, outcome in found:
                log({"merged": f"{key}: its pull request was merged: done",
                     "closed": f"{key}: its pull request was closed without merging: flagged for you",
                     "surprise": f"{key}: merged outside Pokepod: flagged for you",
                     "reopened": f"{key}: its pull request was reopened"}[outcome])
            if found:
                signals.changed.set()
        except Exception as e:
            failures += 1
            log(f"could not check for merges: {e}")
        done += 1
        wait(min(1800, max(1, container.config().agents.github_check_minutes) * 60 * 2 ** min(failures, 4)))
