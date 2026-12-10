"""What became of the lines Dev wrote: how many are still there later, how many were rewritten, and which later commits were
fixes. Pure: it reads text that git printed and counts. The git commands are in `adapters.workspace.blame`.

This is a signal and not a score. A refactor, a rename or a move can rewrite lines without the work having been bad, and a
squash merge hides who wrote what. Whitespace-only changes and moves are ignored (git blame -w -M -C), bulk-format commits can be
skipped with `.git-blame-ignore-revs`, and what could not be traced is counted and shown, never folded into a rate.
"""

from __future__ import annotations

import re

WINDOWS = (7, 30, 90)  # days after the change was merged
DAY = 86400
_FIX = re.compile(r"\b(fix(?:es|ed|ing)?|revert(?:s|ed)?|bug|hotfix|regression)\b", re.I)
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_RECORD = re.compile(r"^([0-9a-f]{40}) \d+ \d+")


def is_fix(subject: str) -> bool:
    """A commit message that says it fixes or reverts something. Words only: a quiet fix is not seen."""
    return bool(_FIX.search(subject or ""))


def added(diff: str) -> dict[str, int]:
    """Lines each file gained, from a diff made with -U0."""
    out: dict[str, int] = {}
    path = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = None if line[4:].strip() == "/dev/null" else line[4:].strip().removeprefix("b/")
        elif line.startswith("+") and path:
            out[path] = out.get(path, 0) + 1
    return out


def removed(diff: str) -> dict[str, list[tuple[int, int]]]:
    """For each file, the (first line, count) of the old lines a diff made with -U0 took away."""
    out: dict[str, list[tuple[int, int]]] = {}
    path = None
    for line in diff.splitlines():
        if line.startswith("--- "):
            path = None if line[4:].strip() == "/dev/null" else line[4:].strip().removeprefix("a/")
        elif path and (m := _HUNK.match(line)):
            count = 1 if m[2] is None else int(m[2])
            if count:
                out.setdefault(path, []).append((int(m[1]), count))
    return out


def blamed(porcelain: str) -> list[str]:
    """The commit each line came from, in line order, from `git blame --line-porcelain`."""
    return [m[1] for line in porcelain.splitlines() if (m := _RECORD.match(line))]


def measure(*, written: int, surviving: int, unattributable: int, rewritten: int, fixes: int) -> dict:
    """One check's numbers. Lines in files that could not be traced are left out of the rates and shown beside them."""
    traced = max(0, written - unattributable)
    rate = (lambda n: round(n / traced, 3)) if traced else (lambda n: None)
    return {"written": written, "traced": traced, "unattributable": unattributable, "surviving": surviving,
            "rewritten": rewritten, "fixes": fixes, "survival": rate(surviving), "churn": rate(rewritten)}


def due(merged_at: int, now: int, done: set[int]) -> list[int]:
    """The windows whose day has come and that have no check yet."""
    return [d for d in WINDOWS if d not in done and now >= merged_at + d * DAY]


def summarize(rows: list[dict], by: str) -> list[dict]:
    """The rows of many checks, grouped by a field (the Dev note's overall outcome, or the model), for one window each.

    Lines are summed, so a large change counts for more than a small one. `tickets` says how many changes stand behind it."""
    groups: dict[tuple[str, int], dict] = {}
    for r in rows:
        g = groups.setdefault((r.get(by) or "none", r["days"]), {"tickets": 0, "written": 0, "traced": 0, "unattributable": 0,
                                                              "surviving": 0, "rewritten": 0, "fixes": 0})
        g["tickets"] += 1
        for k in ("written", "traced", "unattributable", "surviving", "rewritten", "fixes"):
            g[k] += r[k]
    return [{by: name, "days": days, **g,
             "survival": round(g["surviving"] / g["traced"], 3) if g["traced"] else None,
             "churn": round(g["rewritten"] / g["traced"], 3) if g["traced"] else None}
            for (name, days), g in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][0]))]
