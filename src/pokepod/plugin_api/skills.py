"""Finding the Claude Code skills on this machine: a read-only listing by name and one-line description.

A skill is a folder holding a SKILL.md, under `~/.claude/skills` (the person's own) or `<project>/.claude/skills`. This
only reads the front matter of each file. It never runs a skill and never sends anything anywhere.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    source: str  # "user" or "project"
    path: str = field(default="", compare=False)  # the skill's folder


def user_skills_dir(config_dir: str | os.PathLike | None = None) -> Path:
    """Where the person's own skills live: `~/.claude/skills`, or under `config_dir` when one is given."""
    return Path(config_dir or Path.home() / ".claude") / "skills"


def _front_matter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    found: dict[str, str] = {}
    key = ""
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line[:1] not in (" ", "\t") and ":" in line:
            key, _, value = line.partition(":")
            key, value = key.strip(), value.strip()
            found[key] = "" if value in (">", ">-", "|", "|-") else value.strip("\"'")
        elif key and line.strip() and not found.get(key):  # a folded or block value: its first line stands
            found[key] = line.strip()
    return found


def _read(folder: Path, source: str) -> list[Skill]:
    skills = []
    try:
        entries = sorted(p for p in folder.iterdir() if p.is_dir())
    except OSError:
        return []
    for entry in entries:
        try:
            meta = _front_matter((entry / "SKILL.md").read_text(errors="replace"))
        except OSError:
            continue  # a folder with no readable SKILL.md is not a skill
        skills.append(Skill(meta.get("name") or entry.name, meta.get("description", ""), source, str(entry)))
    return skills


def find_skills(workdir: str | os.PathLike | None = None, config_dir: str | os.PathLike | None = None) -> list[Skill]:
    """The skills a run in `workdir` could use: the person's own, then the project's. A name found in both is listed
    once, as the person's own."""
    found = _read(user_skills_dir(config_dir), "user")
    if workdir is not None:
        have = {s.name for s in found}
        found += [s for s in _read(Path(workdir) / ".claude" / "skills", "project") if s.name not in have]
    return found
