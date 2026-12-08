"""A PokeRun's browser check: the PokeRun checkout against main, with the app started as every run starts it."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from pokepod.adapters.runner.toolbox import AppSettings, LocalAppSession, WorktreeToolbox
from pokepod.domain.delivery.branches import PP_DEV
from pokepod.domain.shared import browser as rules


class PokeRunBrowser:
    def __init__(self, *, runs_dir: Path, app_cmd: str, app_url: str = "", app_port: int = 0,
                 threshold: float | None = None, large: float | None = None, clock: Callable[[], float] = time.time,
                 install_cmd: str = ""):
        self._runs_dir = Path(runs_dir)
        self._app = dict(app_cmd=app_cmd, app_url=app_url, app_port=app_port, install_cmd=install_cmd)
        self._threshold = threshold
        self._large = large
        self._clock = clock

    def run(self, key: str, targets: list[dict], base: tuple[str, str]) -> tuple[dict, str]:
        checkout = self._runs_dir / "worktrees" / PP_DEV
        run_id = f"pokerun-{int(self._clock())}"
        session = LocalAppSession(AppSettings(role="qa", worktree=checkout, **self._app))
        head = WorktreeToolbox(worktree=checkout, key=key).head()
        report = session.browser_check(
            key=key, targets=targets, viewports=rules.viewports(None), base=base, head=("PokeRun checkout", head),
            out_dir=str(self._runs_dir / "runs" / key / run_id / "browser"), base_root=str(self._runs_dir / "browser-base"),
            threshold=self._threshold, large=self._large)
        return report, run_id
