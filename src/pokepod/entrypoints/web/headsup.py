"""What the agents said they could not check, grouped by subject so five ways of saying one thing read as one item."""

from __future__ import annotations

import re

# the first subject a line mentions wins, in this order: a dependency version often also says "build"
SUBJECTS = (("dependencies", "Dependencies", r"dependenc|transitive|nuget|package|lock ?file|version"),
            ("build", "The build", r"\bbuild|\bcompil|\bci\b|msbuild|dotnet"),
            ("tests", "The tests", r"\btests?\b|run_tests|pytest|jest"))
OTHER = ("other", "Other")


def subject(text: str) -> str:
    return next((name for name, _, pattern in SUBJECTS if re.search(pattern, text, re.I)), OTHER[0])


def normal(text: str) -> str:
    """A line with the ways of saying "I could not" removed, to spot two agents saying the same thing."""
    out = re.sub(r"[*_`#>-]", " ", text.lower())
    out = re.sub(r"\bnot (?:verified|checked)\b:?|^\s*i\s+|\bi\b", " ", out)
    return " ".join(re.sub(r"[^a-z0-9. ]", " ", out).split()).strip(" .")


def groups(said: list[tuple[str, str]]) -> list[dict]:
    """[(who, line)] as [{subject, title, line, more, who}]: one entry a subject, the shortest line standing for it."""
    found: dict[str, dict] = {}
    for who, text in said:
        group = found.setdefault(subject(text), {"lines": {}, "who": []})
        group["lines"].setdefault(normal(text), text.strip().lstrip("-* "))
        if who not in group["who"]:
            group["who"].append(who)
    titles = {name: title for name, title, _ in SUBJECTS} | dict([OTHER])
    out = []
    for name in [n for n, _, _ in SUBJECTS] + [OTHER[0]]:
        if name in found:
            lines = sorted(found[name]["lines"].values(), key=len)
            out.append({"subject": name, "title": titles[name], "line": lines[0], "more": lines[1:], "who": found[name]["who"]})
    return out
