"""The ticket's change as a readable page: files, hunks, numbered lines, and the choice of unified or side by side."""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlencode

from pokepod.domain.delivery.branches import branch_for
from pokepod.entrypoints.web import diffview
from pokepod.entrypoints.web.viewmodels.base import ViewModel

CAP = 5000  # changed lines drawn on one page; past it a file waits for its "Show this file"
MODES = ("unified", "split")


@dataclass
class FileView:
    file: diffview.FileDiff
    anchor: str
    rendered: bool            # its lines are on the page
    open: bool                # the section starts expanded
    show_href: str = ""       # "Show this file": the same page with this file drawn
    bar: list = field(default_factory=list)  # five cells: add, del or none

    @property
    def lines(self) -> int:
        return self.file.changed


def _bar(adds: int, dels: int) -> list[str]:
    total = adds + dels
    if not total:
        return ["none"] * 5
    a = round(5 * adds / total)
    if adds and a == 0:
        a = 1
    if dels and a == 5:
        a = 4
    return ["add"] * a + ["del"] * (5 - a)


def _href(key: str, mode: str, show: list[int], extra: int | None = None) -> str:
    ids = sorted({*show, *([extra] if extra is not None else [])})
    query = [("view", mode)] + [("show", i) for i in ids]
    return f"/sprints/ticket/{key}/diff?{urlencode(query)}"


@dataclass
class DiffViewModel(ViewModel):
    template = "diff.html"
    active = "board"
    key: str = ""
    label: str = ""            # which diff this is: the branch, the commit, and what it is against
    mode: str = "unified"
    empty: str = ""            # why there is nothing to show
    files: list = field(default_factory=list)
    file_count: int = 0
    adds: int = 0
    dels: int = 0
    held: int = 0              # files whose lines are not drawn yet
    unified_href: str = ""
    split_href: str = ""
    text_href: str = ""
    patch_href: str = ""
    button: dict | None = None  # Dispatch, when the ticket is ready for it

    @classmethod
    def from_text(cls, key: str, text: str, mode: str = "unified", show: list[int] | None = None, label: str = "") -> "DiffViewModel":
        mode = mode if mode in MODES else "unified"
        show = [i for i in (show or []) if i >= 0]
        parsed = diffview.parse(text)
        budget = CAP
        views = []
        for i, f in enumerate(parsed.files):
            drawn = bool(f.hunks) and (i in show or f.changed <= budget)
            if drawn and i not in show:
                budget -= f.changed
            elif drawn:
                budget = max(0, budget - f.changed)
            if drawn:
                diffview.prepare(f, mode == "split")
            views.append(FileView(
                file=f, anchor=f"f{i}", rendered=drawn,
                open=drawn and not f.deleted_only,
                show_href=_href(key, mode, show, i) + f"#f{i}" if f.hunks and not drawn else "",
                bar=_bar(f.adds, f.dels)))
        return cls(
            key=key, label=label, mode=mode, empty="" if parsed.files else "No changes against main.",
            files=views, file_count=len(views), adds=parsed.adds, dels=parsed.dels,
            held=sum(1 for v in views if v.show_href),
            unified_href=_href(key, "unified", show), split_href=_href(key, "split", show),
            text_href=f"/sprints/ticket/{key}/diff?format=text", patch_href=f"/sprints/ticket/{key}/diff.patch")

    @classmethod
    def load(cls, container, key: str, mode: str = "unified", show: list[int] | None = None) -> "DiffViewModel":
        settings = container.settings()
        if not settings.repos:
            return cls(key=key, empty="No repo linked.", mode="unified", text_href=f"/sprints/ticket/{key}/diff?format=text")
        with container.session() as s:
            workspace = s.workspace(settings)
            head = workspace.branch_head(key)
            text = workspace.diff_text(key)
        label = f"{branch_for(key)}" + (f" at commit {head[:10]}" if head else "") + ", against main"
        page = cls.from_text(key, text, mode, show, label)
        from pokepod.entrypoints.web.viewmodels.proposed_pr import dispatch_button, proposal_card
        with container.session() as s:
            page.button = dispatch_button(proposal_card(s, settings, key))
        return page
