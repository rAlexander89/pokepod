"""An agent run's output as a timeline a person can read, with secrets hidden.

The input is the `stream-json` events a run saves, one JSON object per line. All of it is untrusted text: nothing here
builds markup, every string is redacted before it is cut to size, and a line that is not understood is shown as it is.
"""

from __future__ import annotations

import json
import re
from typing import Iterable, Mapping

REDACTED = "[redacted]"
MAX_TEXT = 6000  # one block of what the agent said
MAX_RESULT = 4000  # one tool result, behind "Show"
MAX_SUMMARY = 160  # the one line of a call or a result
MAX_RAW = 500  # a line that is not understood

_SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE_KEY|ACCESS_KEY|CREDENTIAL")
_MIN_SECRET = 6  # shorter values would blank ordinary words

# Shapes that are secrets whatever they are called. Each is bounded or anchored so a large input stays quick.
_SHAPES = tuple(re.compile(p) for p in (
    r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----(?:(?!-----END)[\s\S]){0,20000}(?:-----END [A-Z ]{0,30}PRIVATE KEY-----)?",
    r"\bsk-[A-Za-z0-9_-]{16,}",
    r"\bgh[pousr]_[A-Za-z0-9]{20,}",
    r"\bgithub_pat_[A-Za-z0-9_]{20,}",
    r"\b[spr]k_(?:live|test)_[A-Za-z0-9]{10,}",
    r"\bAIza[0-9A-Za-z_-]{30,}",
    r"\bnpm_[A-Za-z0-9]{30,}",
    r"\bA(?:KIA|SIA)[A-Z0-9]{16}\b",
    r"\bxox[abposr]-[A-Za-z0-9-]{10,}",
    r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}",
))
# Shapes where only the value goes: the name before it stays, so the line still makes sense.
_NAMED = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"(\b(?:Bearer|Basic) +)[A-Za-z0-9._~+/=-]{8,}",
    r"(\b(?:authorization|proxy-authorization|x-api-key|set-cookie|cookie)[\"']? {0,3}: {0,3}[\"']?(?:(?:token|bearer|basic) +)?)"
    r"(?!\[redacted\])[^\r\n;\"']{6,}",
    r"((?:password|passwd|secret|token|api[_-]?key|access[_-]?key)(?:\\{0,3}[\"'])? {0,3}[:=] {0,3}(?:\\{0,3}[\"'])?)"
    r"(?!\[redacted\])[^\s\"'\\,;(){}\[\]<>]{6,}",
    r"(://[^/\s:@\"']{1,100}:)[^/\s@\"']{1,200}(?=@)",
))


def secret_values(environ: Mapping[str, str]) -> tuple[str, ...]:
    """The values of the environment variables whose names say they are secret. A path is a pointer, not the secret."""
    found = {v for k, v in environ.items()
             if _SECRET_NAME.search(k.upper()) and len(v) >= _MIN_SECRET and not v.startswith(("/", "~"))}
    return tuple(sorted(found, key=len, reverse=True))


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    for value in secrets:
        for form in (value, json.dumps(value)[1:-1]):  # as it is, and as it looks inside a JSON string
            text = text.replace(form, REDACTED)
    for shape in _SHAPES:
        text = shape.sub(REDACTED, text)
    for shape in _NAMED:
        text = shape.sub(lambda m: m.group(1) + REDACTED, text)
    return text


def cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[:limit]}… ({len(text) - limit} more characters)"


def one_line(text: str, limit: int = MAX_SUMMARY) -> str:
    first = next((line for line in text.splitlines() if line.strip()), "")
    first = " ".join(first.split())
    return first if len(first) <= limit else first[:limit] + "…"


def parse(lines: Iterable[tuple[int, str | None]], secrets: Iterable[str] = ()) -> list[dict]:
    """(byte offset, line) pairs to events, oldest first. A line of None was too long to read. Each event has `kind`
    (start, text, thinking, tool, result, final or raw) and `at`, the offset of its line."""
    secrets = tuple(secrets)
    names: dict[str, str] = {}  # tool_use id to the tool's name, so a result can say whose it is
    events: list[dict] = []
    for at, line in lines:
        if line is None:
            events.append({"kind": "raw", "at": at, "text": "A line too long to show here. Open the raw file to read it."})
            continue
        if not line.strip():
            continue
        try:
            found = _read(json.loads(line), names, secrets)
        except Exception:  # not JSON, or not the shape it should be: show the line itself
            found = None
        events.extend({**e, "at": at} for e in (found or [_raw(line, secrets)]))
    return events


def _raw(line: str, secrets: tuple) -> dict:
    return {"kind": "raw", "text": cut(redact(line, secrets), MAX_RAW)}


def _read(event: dict, names: dict, secrets: tuple) -> list[dict] | None:
    kind = event["type"]
    if kind == "system" and event.get("subtype") == "init":
        return [{"kind": "start", "model": str(event.get("model") or ""), "tools": len(event.get("tools") or [])}]
    if kind == "result":
        return [_final(event, secrets)]
    if kind not in ("assistant", "user"):
        return None
    content = event["message"]["content"]
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    found = [_block(kind, block, names, secrets) for block in content]
    return [e or _raw(json.dumps(b), secrets) for e, b in zip(found, content)]


def _block(speaker: str, block, names: dict, secrets: tuple) -> dict | None:
    if not isinstance(block, dict):
        return None
    kind = block.get("type")
    if kind in ("text", "thinking"):
        text = redact(str(block.get(kind) or ""), secrets)
        return {"kind": kind, "text": cut(text, MAX_TEXT), "who": speaker}
    if kind == "tool_use":
        name = _tool_name(str(block.get("name") or "tool"))
        names[str(block.get("id"))] = name
        return {"kind": "tool", "name": redact(name, secrets), "summary": _arguments(block.get("input"), secrets)}
    if kind == "tool_result":
        content = block.get("content")
        if isinstance(content, list):
            content = "\n".join(str(c.get("text") or f"[{c.get('type')}]") for c in content if isinstance(c, dict))
        text = redact(str(content or ""), secrets)
        error = bool(block.get("is_error"))
        return {"kind": "result", "name": names.get(str(block.get("tool_use_id")), ""), "error": error,
                "refused": error and _refused(text), "summary": one_line(text) or "(no output)", "text": cut(text, MAX_RESULT)}
    return None


def _tool_name(name: str) -> str:
    """`mcp__gateway__move_ticket` is `gateway: move_ticket`."""
    parts = name.split("__", 2)
    return f"{parts[1]}: {parts[2]}" if len(parts) == 3 and parts[0] == "mcp" else name


def _arguments(given, secrets: tuple) -> str:
    """The short account of a call's arguments: the file, the command or the pattern, else each name and value."""
    if not isinstance(given, dict):
        return one_line(redact(str(given or ""), secrets))
    for main in ("file_path", "command", "pattern", "url", "skill"):
        if given.get(main):
            where = f" in {given['path']}" if main == "pattern" and given.get("path") else ""
            return one_line(redact(f"{given[main]}{where}", secrets))
    said = ", ".join(f"{k}: {v if isinstance(v, str) else json.dumps(v)}" for k, v in given.items())
    return one_line(redact(" ".join(said.split()), secrets))


def _refused(text: str) -> bool:
    """The gateway's policy says `denied: ...`; Claude Code says the permission was not granted."""
    head = text[:300].lower()
    return ("denied:" in head or "permission to use" in head or "requested permissions" in head
            or "haven't granted" in head or "permissionerror" in head)


def _final(event: dict, secrets: tuple) -> dict:
    usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
    tokens = {}
    for label, key in (("input", "input_tokens"), ("output", "output_tokens"), ("cache read", "cache_read_input_tokens"),
                       ("cache write", "cache_creation_input_tokens")):
        if isinstance(usage.get(key), int):
            tokens[label] = usage[key]
    denied = [f"{_tool_name(str(d.get('tool_name')))} {_arguments(d.get('tool_input'), secrets)}".strip()
              for d in event.get("permission_denials") or [] if isinstance(d, dict)]
    ms = event.get("duration_ms")
    return {"kind": "final", "error": bool(event.get("is_error")), "tokens": tokens, "denied": denied[:50],
            "text": cut(redact(str(event.get("result") or event.get("subtype") or ""), secrets), MAX_TEXT),
            "turns": event.get("num_turns") if isinstance(event.get("num_turns"), int) else None,
            "seconds": round(ms / 1000) if isinstance(ms, (int, float)) else None}
