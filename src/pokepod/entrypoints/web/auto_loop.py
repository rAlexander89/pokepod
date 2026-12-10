"""The loop that wakes the pipeline: every 15 seconds, or sooner when a webhook says something changed."""

from __future__ import annotations

import threading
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
            with container.maintenance.working() as allowed:
                if not allowed:  # the database is being rebuilt: skip this pass, the next one runs after
                    continue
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
    scheduler = container.scheduler()  # merges, reviews and Jira: bookkeeping on its own timers, whatever the loop does
    threading.Thread(target=scheduler.loop, args=(threading.Event(),), name="polling", daemon=True).start()
    return thread
