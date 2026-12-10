"""A short log of settings changes, kept beside the config, so fix memory can tell what a person changed to unblock a flag.

Written each time the config is saved. A key whose name looks like a secret is logged with no value (the domain decides).
The log holds the last few hundred changes, stays on this machine, and is deleted with the memory.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from pokepod.domain.board import fix_memory

KEEP = 300


def path_for(config_path: Path) -> Path:
    return config_path.with_name(config_path.name + ".changes.jsonl")


def record(config_path: Path, before: dict, after: dict, now: float | None = None) -> None:
    """Add what differs between two configs. Never fails a save."""
    try:
        known = fix_memory.flatten(before)
        # not memory's own settings, and not the bundled plugins appearing in a config that did not list them yet
        changes = [c for c in fix_memory.setting_changes(before, after)
                   if not c["key"].startswith("memory.") and not (c["key"].startswith("plugins.") and c["key"] not in known)]
        if not changes:
            return
        at = int(now if now is not None else time.time())
        log = path_for(config_path)
        old = log.read_text().splitlines() if log.exists() else []
        lines = old + [json.dumps({"at": at, **c}) for c in changes]
        log.write_text("\n".join(lines[-KEEP:]) + "\n")
    except Exception:
        return


def since(config_path: Path, at: int) -> list[dict]:
    """The changes made after `at`, with the first old value and the last new value of each key."""
    out: dict[str, dict] = {}
    for c in _all(config_path):
        if c["at"] < at:
            continue
        if c["key"] in out:
            out[c["key"]]["new"] = c["new"]
        else:
            out[c["key"]] = {"key": c["key"], "old": c["old"], "new": c["new"]}
    return [c for c in out.values() if c["old"] != c["new"] or c["new"] == fix_memory.HIDDEN]  # a secret shows as changed


def last_changed(config_path: Path) -> dict[str, int]:
    return {c["key"]: c["at"] for c in _all(config_path)}


def clear(config_path: Path) -> None:
    path_for(config_path).unlink(missing_ok=True)


def _all(config_path: Path) -> list[dict]:
    rows = []
    try:
        for line in path_for(config_path).read_text().splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    except OSError:
        pass
    return rows
