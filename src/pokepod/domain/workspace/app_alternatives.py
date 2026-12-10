"""When the command an app is started with answers with an error page, another command for the same app may render. Pure.

The Apps page already tries every way in turn. A run does the same for itself, once, when the app it started answers with a
5xx: it starts the next candidate, and says which one worked and why the first did not. The saved command is never changed
by a run: the answer says what was used and why, and the person decides whether to save it.
"""

from __future__ import annotations

import re

CAUSES = {"cloud": "needs cloud bindings", "login": "asks for a sign-in", "database": "cannot reach its database",
          "env": "is missing a setting"}
MAX_TRIES = 4


def short(command: str) -> str:
    """`pnpm --filter x run dev --port {port}` as `dev`: the script is what a person recognises."""
    m = re.search(r"-m\s+(uvicorn|flask|gunicorn)\b|(?:^|[\s/])(bin/dev|bin/rails|foreman|honcho|air)\b|\b(go run)\b", command)
    if m:
        return next(g for g in m.groups() if g)
    m = re.search(r"\b(?:run\s+|make\s+)?(dev|start|serve|run)\b", command)
    return m.group(1) if m else command[:40]


def said(seen: dict) -> str:
    """What the error page said about itself, in a few words."""
    status = seen.get("status") or ""
    why = CAUSES.get(seen.get("cause") or "", "")
    return f"returned HTTP {status}" + (f" ({why})" if why else "")


def reason(e) -> str:
    """Why another start failed, from its failure."""
    first = str(e).strip().splitlines()[0] if str(e).strip() else "did not start"
    return first.removeprefix("the app did not start: ")[:160]


def summary(tried: list[dict], worked: str = "") -> str:
    """One sentence: each way that failed and why, and the one that worked."""
    failed = "; ".join(f"`{t['short']}` {t['said']}" for t in tried if t["command"] != worked)
    if worked:
        return (f"{failed}; `{short(worked)}` rendered, so this run used it. The saved command is unchanged: save the one "
                "that works in Settings > Apps if it should be the default.")
    return f"{failed}. Every way was tried and none rendered."


def others(found: list[str], current: str) -> list[str]:
    """The commands to try after `current`, best first, each once."""
    seen = {current.strip()}
    out = []
    for c in found:
        if c and c.strip() not in seen:
            seen.add(c.strip())
            out.append(c)
    return out[:MAX_TRIES]
