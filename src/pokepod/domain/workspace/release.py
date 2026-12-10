"""Versions, releases and the changelog. Pure: nothing here reads a file, the network or the clock.

A version is `MAJOR.MINOR.PATCH`, optionally followed by a pre-release part: `0.1.0a1` (alpha), `0.1.0b2` (beta) or
`0.1.0rc1`. That is PEP 440, which is what the package metadata holds. A release tag is the same with a `v` in front
(`v0.1.0a1`). Tags written the other way (`v0.1.0-alpha.1`) are read as the same version.

The order is the usual one: alpha < beta < release candidate < the release itself, and a higher number is later.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-._]?(a|alpha|b|beta|rc)[-._]?(\d+))?$", re.IGNORECASE)
_RANK = {"a": 0, "b": 1, "rc": 2, "": 3}  # a final release sorts after every pre-release of the same number
_KIND = {"alpha": "a", "beta": "b"}


@dataclass(frozen=True, order=True)
class Version:
    major: int
    minor: int
    patch: int
    rank: int = 3  # 0 alpha, 1 beta, 2 release candidate, 3 final
    pre: int = 0

    @property
    def is_pre(self) -> bool:
        return self.rank < 3

    @property
    def text(self) -> str:
        """The PEP 440 form, as the package metadata holds it: 0.1.0a1."""
        base = f"{self.major}.{self.minor}.{self.patch}"
        return base if not self.is_pre else base + ("a", "b", "rc")[self.rank] + str(self.pre)

    @property
    def tag(self) -> str:
        return "v" + self.text

    def __str__(self) -> str:
        return self.text


def parse(text: str) -> Optional[Version]:
    """A version or a release tag as a Version, or None when it is not one (a branch name, a date, a typo)."""
    m = _VERSION.match((text or "").strip())
    if not m:
        return None
    major, minor, patch, kind, number = m.groups()
    kind = (kind or "").lower()
    kind = _KIND.get(kind, kind)
    return Version(int(major), int(minor), int(patch), _RANK[kind], int(number) if kind else 0)


@dataclass(frozen=True)
class Release:
    tag: str
    version: Version
    prerelease: bool  # what GitHub says, or what the version says: either makes it one
    url: str = ""
    published: str = ""
    notes: str = ""


def releases(api_rows: Iterable[dict]) -> list[Release]:
    """The usable releases in what GitHub's releases API answered: drafts and tags that are not versions are left out.
    Newest first."""
    out = []
    for row in api_rows or []:
        if not isinstance(row, dict) or row.get("draft"):
            continue
        tag = str(row.get("tag_name") or "")
        version = parse(tag)
        if version is None:
            continue
        out.append(Release(tag=tag, version=version, prerelease=bool(row.get("prerelease")) or version.is_pre,
                           url=str(row.get("html_url") or ""), published=str(row.get("published_at") or "")[:10],
                           notes=str(row.get("body") or "")))
    return sorted(out, key=lambda r: r.version, reverse=True)


def pick(found: list[Release], *, pre: bool = False) -> Optional[Release]:
    """The release to offer. The newest release; with `pre` False the newest one that is not a pre-release, and when there
    is none yet (every release so far is an alpha) the newest pre-release, so a fresh project still has something to offer."""
    if not found:
        return None
    if pre:
        return found[0]
    stable = [r for r in found if not r.prerelease]
    return stable[0] if stable else found[0]


NEWER, SAME, OLDER = "newer", "same", "older"


def compare(current: Version, target: Version) -> str:
    """What the target is, next to what is installed."""
    return NEWER if target > current else SAME if target == current else OLDER


# --- the changelog ---------------------------------------------------------------------------------------------------------

_HEADING = re.compile(r"^##\s+\[?([^\]\s]+)\]?(?:\s*[-–—]\s*(.*))?$")


@dataclass(frozen=True)
class Section:
    version: Optional[Version]  # None for "Unreleased"
    name: str
    date: str
    body: str


def sections(text: str) -> list[Section]:
    """The `## [0.1.0a1] - 2026-12-10` sections of a CHANGELOG.md, in the order written (newest first)."""
    out: list[Section] = []
    name = date = ""
    body: list[str] = []
    started = False

    def close() -> None:
        if started:
            out.append(Section(parse(name), name, date, "\n".join(body).strip("\n")))

    for line in (text or "").splitlines():
        m = _HEADING.match(line)
        if m:
            close()
            started, name, date, body = True, m.group(1), (m.group(2) or "").strip(), []
        elif started:
            body.append(line)
    close()
    return out


def entries_between(text: str, after: Optional[Version], upto: Optional[Version]) -> list[Section]:
    """The released sections newer than `after` and no newer than `upto`: what an update brings. `after` None means all."""
    return [s for s in sections(text)
            if s.version is not None and (after is None or s.version > after) and (upto is None or s.version <= upto)]


def summary(found: list[Section], limit: int = 12) -> str:
    """The bullet lines of those sections, as a few lines of plain text for a notice. Headings are left out."""
    lines = []
    for s in found:
        for line in s.body.splitlines():
            if line.lstrip().startswith(("- ", "* ")):
                lines.append(line.strip()[2:].strip().replace("`", ""))  # prose: never read as a command to spell out
    more = len(lines) - limit
    return "\n".join(lines[:limit]) + (f"\n...and {more} more" if more > 0 else "")


# --- the version in pyproject.toml, the one place it is written --------------------------------------------------------------

_PYPROJECT_VERSION = re.compile(r'^(version\s*=\s*)"([^"]*)"', re.MULTILINE)


def pyproject_version(text: str) -> str:
    m = _PYPROJECT_VERSION.search(text or "")
    return m.group(2) if m else ""


def bump_pyproject(text: str, new: str) -> str:
    """pyproject.toml with its version set to `new`. Raises when `new` is not a version or there is no version line."""
    v = parse(new)
    if v is None:
        raise ValueError(f"{new!r} is not a version like 0.1.0a1 or 1.2.3")
    if not _PYPROJECT_VERSION.search(text):
        raise ValueError("pyproject.toml has no version line")
    return _PYPROJECT_VERSION.sub(lambda m: f'{m.group(1)}"{v.text}"', text, count=1)
