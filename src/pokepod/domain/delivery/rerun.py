"""A person asking one agent to run again, with instructions and commands that hold for that run only. Pure.

The request is a note on the ticket. The next run of that role takes it and writes that it did, so no later run sees it.
"""

from __future__ import annotations

import json
import re

REQUEST = "rerun_request"  # {"role", "instruction", "commands"}
TAKEN = "rerun_run"  # "<role>-<time>": the run folder that took the request


def encode(role: str, instruction: str, commands: list[str]) -> str:
    return json.dumps({"role": role, "instruction": instruction.strip()[:2000], "commands": list(commands)})


def _read(event) -> dict | None:
    try:
        data = json.loads(event.detail or "")
        return {"role": str(data["role"]), "instruction": str(data.get("instruction", "")),
                "commands": [str(c) for c in data.get("commands") or ()], "at": event.at}
    except (ValueError, KeyError, TypeError):
        return None


def last_request(history) -> dict | None:
    return next((r for e in reversed(history) if e.kind == REQUEST and (r := _read(e))), None)


def pending(history, role: str) -> dict | None:
    """The request waiting for a run of `role`, or None."""
    waiting = None
    for e in history:
        if e.kind == REQUEST:
            asked = _read(e)
            waiting = asked if asked and asked["role"] == role else waiting
        elif e.kind == TAKEN and (e.detail or "").startswith(f"{role}-"):
            waiting = None
    return waiting


def results(history) -> list[dict]:
    """[{command, ok}]: how the commands approved for the last re-run went."""
    asked, out = None, {}
    for e in history:
        if e.kind == REQUEST:
            asked, out = _read(e), {}
        elif asked and e.kind == "command" and e.actor == asked["role"]:
            found = re.match(r"exit (-?\d+) in [^|]*\| (.*)", e.detail or "")
            if found and found[2] in [" ".join(c.split()) for c in asked["commands"]]:
                out[found[2]] = found[1] == "0"
    return [{"command": command, "ok": ok} for command, ok in out.items()]


def brief(asked: dict) -> str:
    """What the run is told, ahead of the ticket."""
    text = "THE PERSON ASKED FOR THIS RE-RUN. Their instruction comes first; then check whatever else you normally would.\n"
    if asked["instruction"]:
        text += f"Their instruction:\n{asked['instruction']}\n"
    if asked["commands"]:
        text += ("They approved these commands for this run only. Run each with run_command, exactly as written, and report "
                 "what happened:\n" + "".join(f"- {c}\n" for c in asked["commands"]))
    return text + "\n"
