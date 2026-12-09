"""A commit message that passes the repo's own rules. Pure.

The rules are read as text from a commitlint config: its JavaScript is never run, so only what it states plainly is
followed. Two styles: the default (a conventional subject with no ticket key, the key in a `Refs:` trailer) and "key"
(`KEY: message`), for repos that want that.
"""

from __future__ import annotations

import json
import re
import textwrap
from dataclasses import dataclass, replace

FILES = ("commitlint.config.js", "commitlint.config.cjs", "commitlint.config.mjs", "commitlint.config.ts", ".commitlintrc",
         ".commitlintrc.json", ".commitlintrc.yaml", ".commitlintrc.yml", ".commitlintrc.js", ".commitlintrc.cjs",
         "package.json")
STYLES = ("conventional", "key")
TYPES = ("build", "chore", "ci", "docs", "feat", "fix", "perf", "refactor", "revert", "style", "test")
_HEADER = re.compile(r"^(?P<type>[a-z]+)(?:\((?P<scope>[^)]*)\))?(?P<bang>!)?:\s*(?P<subject>.*)$", re.IGNORECASE)
_TRAILER = re.compile(r"^[A-Za-z][A-Za-z-]*: \S.*$")
_TICKET_TRAILERS = ("Refs", "Closes")


@dataclass(frozen=True)
class Rules:
    header_max: int = 72
    body_max: int = 72
    scope: str = "never"  # "never", "any" or "required"
    key_in_subject: bool = False
    types: tuple[str, ...] = TYPES
    trailers: tuple[str, ...] = _TICKET_TRAILERS  # where the ticket key may go
    source: str = ""  # the file they were read from; "" for the default
    unread: str = ""  # a config that is there but states nothing Pokepod can read

    def summary(self) -> str:
        said = (f"header at most {self.header_max} characters, body lines at most {self.body_max}, "
                f"{ {'never': 'no scope', 'any': 'scope optional', 'required': 'a scope is required'}[self.scope] }, "
                f"types {', '.join(self.types)}")
        if self.unread:
            return f"Pokepod's default ({said}); {self.unread} is too custom to read"
        return f"{self.source or 'Pokepod default'}: {said}"


def _rule(text: str, name: str) -> tuple[int, str, str] | None:
    """(level, when, value) of `name: [2, 'always', 50]` in JS, JSON or YAML."""
    found = re.search(rf"""["']?{re.escape(name)}["']?\s*:\s*\[\s*(\d)\s*(?:,\s*["']?(always|never)["']?\s*)?(?:,\s*(\d+|\[[^\]]*\]))?""", text)
    return (int(found[1]), found[2] or "always", found[3] or "") if found else None


def read(files: dict[str, str]) -> Rules:
    """The rules the first commitlint config among `files` (name -> text) states, over the default."""
    for name in FILES:
        text = files.get(name)
        if text is None:
            continue
        if name == "package.json":
            try:
                block = json.loads(text).get("commitlint")
            except (ValueError, AttributeError):
                continue
            if not block:
                continue
            text = json.dumps(block)
        text = re.sub(r"(?m)^\s*(//|#).*$", "", text)
        rules, read_any = Rules(source=name), False
        if "config-conventional" in text:
            rules, read_any = replace(rules, header_max=100, body_max=100, scope="any"), True
        for field, rule in (("header_max", "header-max-length"), ("body_max", "body-max-line-length")):
            if found := _rule(text, rule):
                read_any = True
                if found[0] and found[2].isdigit():
                    rules = replace(rules, **{field: int(found[2])})
        if found := _rule(text, "scope-empty"):
            read_any = True
            if found[0]:
                rules = replace(rules, scope="never" if found[1] == "always" else "required")
        if found := _rule(text, "type-enum"):
            read_any = True
            listed = tuple(re.findall(r"[a-z]+", found[2]))
            if found[0] and listed:
                rules = replace(rules, types=listed)
        if found := _rule(text, "subject-no-ticket"):
            read_any = True
            rules = replace(rules, key_in_subject=not found[0])
        if _rule(text, "ticket-trailer-key"):
            read_any = True
            allowed = tuple(k for k in _TICKET_TRAILERS if re.search(rf"\b{k}\b", text))
            rules = replace(rules, trailers=allowed or rules.trailers)
        return rules if read_any else Rules(unread=name)
    return Rules()


def _split(message: str) -> tuple[str, list[str], list[str]]:
    """(header, body lines, trailer lines). Trailers are the last block when every line of it is one."""
    lines = [line.rstrip() for line in message.replace("\r", "").strip().split("\n")]
    header, rest = lines[0].strip(), lines[1:]
    while rest and not rest[0]:
        rest = rest[1:]
    blocks = "\n".join(rest).split("\n\n") if rest else []
    trailers: list[str] = []
    if blocks and all(_TRAILER.match(line) for line in blocks[-1].split("\n")):
        trailers = blocks.pop().split("\n")
    return header, "\n\n".join(blocks).split("\n") if blocks else [], trailers


def _without(key: str, text: str) -> str:
    cut = re.sub(rf"\s*[\[(]{re.escape(key)}[\])]", "", text)  # a scope or a bracketed mention: the colon after it stays
    cut = re.sub(rf"\b{re.escape(key)}\b\s*[:\-]?", " ", cut)
    return " ".join(cut.split()).strip(" :-")


def _kind(subject: str, types: tuple[str, ...]) -> str:
    first = subject.split(" ", 1)[0].lower()
    guess = {"fix": "fix", "fixes": "fix", "add": "feat", "adds": "feat", "document": "docs", "test": "test",
             "rename": "refactor", "refactor": "refactor"}.get(first, "chore")
    return guess if guess in types else "chore" if "chore" in types else types[0]


def _wrap(lines: list[str], width: int) -> list[str]:
    out: list[str] = []
    for line in lines:
        if len(line) <= width or "://" in line:
            out.append(line)
            continue
        bullet = re.match(r"\s*(?:[-*]\s+|\d+\.\s+)?", line)[0]
        out += textwrap.wrap(line, width, subsequent_indent=" " * len(bullet), break_long_words=False,
                             break_on_hyphens=False) or [""]
    return out


def build(key: str, message: str, rules: Rules, style: str = "conventional") -> str:
    """The agent's message as the repo wants it. The key goes where the style says; nothing the agent wrote is lost."""
    if style == "key":
        return message if key in message else f"{key}: {message}"
    header, body, trailers = _split(message)
    if not rules.key_in_subject:
        header = _without(key, header)
    found = _HEADER.match(header)
    kind = found["type"].lower() if found else ""
    subject = (found["subject"] if found else header).strip().rstrip(".")
    scope = (found["scope"] or "") if found else ""
    if subject[:1].isupper() and not subject[1:2].isupper():
        subject = subject[0].lower() + subject[1:]
    if kind not in rules.types:
        kind = _kind(subject, rules.types)
    prefix = kind + (f"({scope})" if scope and rules.scope != "never" else "") + ("!" if found and found["bang"] else "") + ": "
    room = rules.header_max - len(prefix)
    if len(subject) > room > 0:  # cut at a word, and keep the whole sentence in the body
        short = subject[:room + 1].rsplit(" ", 1)[0] if " " in subject[:room + 1] else subject[:room]
        body = [subject[0].upper() + subject[1:] + "."] + ([""] + body if body else [])
        subject = short[:room].rstrip(" ,;:-")
    ticket = [t for t in trailers if t.split(":", 1)[0] in _TICKET_TRAILERS and key in t and t.split(":", 1)[0] in rules.trailers]
    others = [t for t in trailers if not (t.split(":", 1)[0] in _TICKET_TRAILERS and key in t)]
    parts = [prefix + subject]
    if body:
        parts.append("\n".join(_wrap(body, rules.body_max)))
    parts.append("\n".join((ticket or [f"{rules.trailers[0]}: {key}"]) + others))
    return "\n\n".join(parts)


def problems(key: str, message: str, rules: Rules, style: str = "conventional") -> list[str]:
    """What the repo's check would still refuse, each naming its rule and what to do."""
    if style == "key":
        return []
    header, body, _ = _split(message)
    found = _HEADER.match(header)
    out = []
    if not found or not found["subject"].strip():
        out.append("subject-empty: write one line saying what changed")
    if len(header) > rules.header_max:
        out.append(f"header-max-length: keep the first line within {rules.header_max} characters")
    if found and rules.scope == "required" and not found["scope"]:
        out.append("scope-empty: this repo requires a scope; write the first line as type(scope): what changed")
    project = key.rsplit("-", 1)[0]
    if found and not rules.key_in_subject and re.search(rf"\b{re.escape(project)}-\d+\b", found["subject"]):
        out.append("subject-no-ticket: take the ticket number out of the first line")
    if any(len(line) > rules.body_max and "://" not in line for line in body):
        out.append(f"body-max-line-length: break the long word or line to fit {rules.body_max} characters")
    return out
