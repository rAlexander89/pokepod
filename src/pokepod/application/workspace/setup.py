"""Setup: where each step stands, the checks behind "Test it", and what a person chose to skip, confirm or dismiss.

Nothing here changes a setting. Saving a step goes through the same Container methods Settings uses; this only keeps
the person's choices (`Config.setup`) and the notes from checks that failed. Checks are injected, so tests use fakes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from pokepod.domain.workspace import setup_steps as steps
from pokepod.domain.workspace.config import Config


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    message: str = ""
    lines: tuple = ()  # what each part found, for a check with several parts
    picture: str = ""  # a screenshot file, where the check took one


class SetupService:
    def __init__(self, *, load: Callable[[], Config], save: Callable[[Config], None],
                 facts: Callable[[Config], steps.Facts], tests: dict[str, Callable[[], CheckResult]]):
        self._load, self._save, self._facts, self._tests = load, save, facts, tests

    def statuses(self, cfg: Config | None = None) -> list[steps.Status]:
        cfg = cfg or self._load()
        return steps.statuses(cfg, self._facts(cfg))

    def snapshot(self) -> dict:
        """Everything a page or the terminal shows about setup, from one read."""
        cfg = self._load()
        sts = steps.statuses(cfg, self._facts(cfg))
        return {"statuses": sts, "done": steps.done_count(sts), "total": len(steps.STEPS), "left": steps.remaining(sts),
                "resume": steps.first_open(sts), "new": steps.is_new(cfg), "notice": steps.needs_notice(cfg, sts),
                "notice_text": steps.notice_text(sts), "finished": cfg.setup.finished, "dismissed": cfg.setup.dismissed}

    def begin(self) -> None:
        """A person acts in the stepper. On an install with nothing in it, remember that setup began here, so the defaults
        it started with (autopilot, the bundled plugins) are shown for them to confirm and not counted as chosen."""
        cfg = self._load()
        if steps.is_new(cfg) and not cfg.setup.started:
            cfg.setup.started = True
            self._save(cfg)

    def check(self, step: str) -> CheckResult | None:
        """Run the step's check, if it has one, and keep what it found: a failure moves the step to needs attention with
        the reason, a pass clears it. A pass on the machine check also confirms that step."""
        run = self._tests.get(step)
        if run is None:
            return None
        try:
            result = run()
        except Exception as e:  # a check that cannot run is a failed check, with its own words
            result = CheckResult(False, f"the check could not run: {e}")
        self.begin()
        cfg = self._load()
        cfg.set_setup_broken(step, "" if result.ok else result.message)
        if result.ok and step == "machine":
            cfg.confirm_setup_step(step)
        self._save(cfg)
        return result

    def check_all(self) -> dict[str, CheckResult]:
        """"Run setup again": every check, so a saved value that stopped working shows as needing attention."""
        return {step: self.check(step) for step in self._tests}

    def skip(self, step: str) -> None:
        self._known(step)
        self.begin()
        cfg = self._load()
        cfg.skip_setup_step(step)
        self._save(cfg)

    def confirm(self, step: str) -> None:
        self._known(step)
        self.begin()
        cfg = self._load()
        cfg.confirm_setup_step(step)
        self._save(cfg)

    def finish(self) -> None:
        cfg = self._load()
        cfg.setup.finished = True
        self._save(cfg)

    def dismiss(self) -> None:
        cfg = self._load()
        cfg.setup.dismissed = True
        self._save(cfg)

    def reopen(self) -> None:
        """"Run setup again": the notice may come back if something is open, and the install counts as in use."""
        cfg = self._load()
        cfg.setup.dismissed = False
        self._save(cfg)

    @staticmethod
    def _known(step: str) -> None:
        if step not in steps.IDS:
            raise ValueError(f"no setup step called {step!r}")
