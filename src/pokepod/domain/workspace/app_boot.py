"""How long to wait for an app to answer. Pure.

A plain dev server answers in a second or two. A command that binds cloud resources or starts containers (`sst bind`,
`docker compose`, `make`) takes half a minute and more before it listens, and so does one that compiles or boots a
framework first (`go run`, `bin/dev`, `rails server`, `foreman`), and a wait that is too short calls a working app
broken. So the wait comes from three things, most specific first: what the person saved for the app, how long the app's own
earlier successful start took (recorded, with room to be slower), and what kind of command it is.
"""

from __future__ import annotations

import re

PLAIN = 60  # a dev server: seconds
SLOW = 180  # a command that binds cloud resources or starts a stack
FIXED = 300  # an app at a fixed address (make go builds and starts several services)
CEILING = 900  # never wait longer than this for one start
_SLOW = re.compile(r"\bsst\s+(?:bind|dev)\b|\bcdk\b|docker[ -]compose\b|\bmake\b|\bterraform\b|\bpulumi\b|\bsls\b|\bserverless\b"
                   r"|\bgo\s+run\b|\bbin/(?:dev|rails)\b|\brails\s+(?:s|server)\b|\bforeman\b|\bhoncho\b|\bair\b|\bcargo\s+run\b")


def slow(command: str) -> bool:
    return bool(_SLOW.search(command or ""))


def seconds(value) -> int:
    """A saved or recorded number of seconds, or 0 when it is not one."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 0
    return n if 0 < n <= CEILING else 0


def budget(command: str, *, fixed: bool = False, saved=0, recorded=0) -> float:
    """Seconds to wait for the app to answer. What the person saved wins. Otherwise twice the recorded start (so a slower
    day is not a failure) and never less than the command's own kind of wait."""
    saved, recorded = seconds(saved), seconds(recorded)
    if saved:
        return float(saved)
    base = FIXED if fixed else SLOW if slow(command) else PLAIN
    if recorded:
        base = max(base, recorded * 2 + 15)
    return float(min(base, CEILING))


def remembered(old, took) -> int:
    """The start time to keep after a successful start that took `took` seconds: the first one is kept, and a slower one
    replaces it, so the wait follows the app and never shrinks below what it has needed."""
    try:
        took = max(1, int(round(float(took)))) if took else 0
    except (TypeError, ValueError):
        took = 0
    return max(seconds(old), min(took, CEILING))
