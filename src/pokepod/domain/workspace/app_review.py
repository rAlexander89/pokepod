"""Is a saved app started the way the repo's own instructions say? Pure.

After an upgrade, a saved command that is not the one the docs name (saved `start`, the README says `dev`) is shown to the
person with both commands side by side. Nothing here changes a saved command.
"""

from __future__ import annotations

import re

_FLAGS = re.compile(r"\s--?(?:port|host|stage)\b[= ]?\S*|\s\{port\}|\s--(?=\s|$)")
_SCRIPTS = ("dev", "start", "serve", "run")


def _plain(command: str) -> str:
    return _FLAGS.sub("", " " + (command or "")).strip()


def _split(command: str) -> tuple[list[str], int]:
    """The words of a command without its port flags, and where its script is (-1 when it has none): the first script name
    after `run` or `make`."""
    words = _plain(command).split()
    for i, w in enumerate(words):
        if w in ("run", "make"):
            at = next((j for j in range(i + 1, len(words)) if words[j] in _SCRIPTS), -1)
            if at >= 0:
                return words, at
    return words, -1


def family(command: str) -> str:
    """The command without its script and port flags: the same app started by `dev` or by `start` has the same family."""
    words, at = _split(command)
    return " ".join(w for i, w in enumerate(words) if i != at)


def script_of(command: str) -> str:
    words, at = _split(command)
    return words[at] if at >= 0 else ""


def review(saved: list[dict], found: list[dict]) -> list[dict]:
    """[{app, old, new, why, source, root}] for each saved app whose command has the same family as a candidate the docs
    name, while the saved script is not the one named."""
    out = []
    for a in saved:
        fam, script = family(a["command"]), script_of(a["command"])
        if not fam or not script:
            continue
        mine = [c for c in found if family(c["command"]) == fam]
        named = next((c for c in mine if c.get("docs")), None)
        if not named or script_of(named["command"]) == script:
            continue
        broken = next((c for c in mine if script_of(c["command"]) == script and c.get("docs_broken")), None)
        said = broken["docs_broken"] if broken else named["docs"]
        out.append({"app": a["name"], "old": a["command"], "new": named["command"], "why": said["sentence"],
                    "source": said["source"], "root": a["root"]})
    return out
