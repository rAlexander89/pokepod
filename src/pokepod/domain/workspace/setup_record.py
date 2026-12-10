"""What a person chose in setup: steps skipped, steps confirmed with nothing to save, notes from the last check. Pure.

Never a secret, and never anything that decides what an agent may do: states are computed from the real settings."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class SetupRecord:
    skipped: list = field(default_factory=list)  # step ids left for now
    confirmed: list = field(default_factory=list)  # steps the person checked or accepted as they are
    broken: dict = field(default_factory=dict)  # step id -> why the last check failed
    finished: bool = False  # Finish was pressed
    dismissed: bool = False  # the notice was dismissed; the checklist stays in Settings
    started: bool = False  # setup began in the stepper, on an install that had nothing: its defaults were not chosen

    def is_empty(self) -> bool:
        return not (self.skipped or self.confirmed or self.broken or self.finished or self.dismissed or self.started)
