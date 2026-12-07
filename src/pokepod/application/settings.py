"""What the harness is configured with, as the use cases see it. Built from the workspace config."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pokepod.domain.board.errors import BoardError
from pokepod.domain.shared.concurrency import Limits


@dataclass(frozen=True)
class RepoSettings:
    name: str
    path: str
    remote: str = ""  # org/repo it pushes to
    forge: str = ""  # the source control the user chose; "local" for plain git; "" means not chosen yet
    host: str = ""  # the GitLab host


@dataclass(frozen=True)
class Settings:
    repos: tuple[RepoSettings, ...] = ()
    runs_dir: Path = Path("pokepod-runs")
    test_cmd: str = ""
    app_cmd: str = ""
    app_url: str = ""
    regression_url: str = ""
    model: str = ""
    claude_code_access: bool = False
    auto_run: bool = False
    plan_approval: bool = True  # staff's finished plan waits for a person; False sends it straight to dev
    plan_for_ready_tickets: bool = True  # a ticket synced as Ready for Dev is planned here first
    pr_replies: str = "ask"  # "ask": replies and branch updates wait for the person; "auto": the PR agent sends them
    bot_domain: str = ""  # empty when bots are off
    bot_credentials: str = ""
    limits: Limits = Limits()  # how many agent runs may be in flight at once
    app_base_port: int = 0  # 0: any free port; else the app command's {port} is this plus the run's slot number

    def repo_path(self, name: str | None = None) -> Path:
        repos = {r.name: r for r in self.repos}
        if not repos:
            raise BoardError("no internal repo is linked; add one on the Links page")
        if name is None:
            if len(repos) > 1:
                raise BoardError("several repos are linked; this page supports one")
            name = next(iter(repos))
        return Path(repos[name].path)

    def link(self) -> RepoSettings | None:
        return self.repos[0] if self.repos else None

    def repo_slug(self) -> str:
        if not self.repos or not self.repos[0].remote:
            raise BoardError("the linked repo has no GitHub remote (org/repo) set")
        return self.repos[0].remote
