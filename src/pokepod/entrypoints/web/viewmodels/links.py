"""The links page: the repos and Jira boards this workflow is linked to, and checking that they resolve."""

from __future__ import annotations

from dataclasses import dataclass, field

from pokepod.domain.workspace.config import ConfigError
from pokepod.entrypoints.web.viewmodels.base import ViewModel


@dataclass
class LinksPanelViewModel(ViewModel):
    """The lists of repos and boards. It is a page fragment: the commands below replace it in place."""
    template = "_links.html"
    repos: list = field(default_factory=list)
    boards: list = field(default_factory=list)
    error: str | None = None
    routing: dict | None = None  # label mapping and each other repo's commands, when several repos are linked

    @classmethod
    def load(cls, container, error: str | None = None) -> "LinksPanelViewModel":
        c = container.config()
        return cls(repos=c.repos, boards=c.boards, error=error,
                   routing=container.repo_settings_view() if len(c.repos) > 1 else None)

    # --- what a person can do ----------------------------------------------------------------

    @classmethod
    def add_repo(cls, container, name: str, path: str) -> "LinksPanelViewModel":
        panel = cls._change(container, lambda c: c.add_repo(name, path))
        if not panel.error:  # a repo was attached: the environment scout looks at its apps, in the background
            try:
                container.scout_desk().on_attach()
            except Exception:
                pass
        return panel

    @classmethod
    def set_labels(cls, container, text: str) -> "LinksPanelViewModel":
        try:
            container.set_repo_labels(text)
        except ConfigError as e:
            return cls.load(container, str(e))
        return cls.load(container)

    @classmethod
    def set_commands(cls, container, name: str, test_cmd: str, install_cmd: str, build_cmd: str) -> "LinksPanelViewModel":
        try:
            container.set_repo_commands(name, test_cmd, install_cmd, build_cmd)
        except ConfigError as e:
            return cls.load(container, str(e))
        return cls.load(container)

    @classmethod
    def set_commit_style(cls, container, name: str, style: str) -> "LinksPanelViewModel":
        return cls._change(container, lambda c: c.set_commit_style(name, style))

    @classmethod
    def remove_repo(cls, container, name: str) -> "LinksPanelViewModel":
        return cls._change(container, lambda c: c.remove_repo(name))

    @classmethod
    def add_board(cls, container, provider: str, ref: str, label: str) -> "LinksPanelViewModel":
        def link(c):
            vetted, name = container.vet_board(ref, label)
            c.add_board(provider, vetted, name)
        return cls._change(container, link)

    @classmethod
    def remove_board(cls, container, provider: str, ref: str) -> "LinksPanelViewModel":
        return cls._change(container, lambda c: c.remove_board(provider, ref))

    @classmethod
    def _change(cls, container, change) -> "LinksPanelViewModel":
        c = container.config()
        error = None
        try:
            change(c)
            container.save_config(c)
        except ConfigError as e:
            error = str(e)
        return cls(repos=c.repos, boards=c.boards, error=error,
                   routing=container.repo_settings_view() if len(c.repos) > 1 else None)


@dataclass
class LinksViewModel(LinksPanelViewModel):
    template = "links.html"
    active = "links"


@dataclass(frozen=True)
class CheckRow:
    kind: str
    name: str
    ok: bool
    detail: str


@dataclass
class CheckViewModel(ViewModel):
    template = "_check.html"
    rows: list = field(default_factory=list)

    @classmethod
    def run(cls, container, issue_reader) -> "CheckViewModel":
        """Check every linked repo and board, and report each."""
        c = container.config()
        rows = [CheckRow("repo", r.name, *_ok_detail(container.check_repo(r))) for r in c.repos]
        rows += [CheckRow(f"board ({b.provider})", b.ref, *_ok_detail(container.check_board(b, issue_reader))) for b in c.boards]
        return cls(rows=rows)


def _ok_detail(result) -> tuple[bool, str]:
    return result.ok, result.detail
