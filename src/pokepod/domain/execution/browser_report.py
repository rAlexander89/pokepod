"""What a browser check found, as pure rules: hiding secrets, reading the app's log, marking each error new, fixed or
unchanged against the base, saying it in one line, and deciding whether QA may approve over it."""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pokepod.domain.execution.run_output import REDACTED, cut, redact

MAX_MESSAGE = 600
MAX_ERRORS = 200
EXPLAIN_MIN = 20  # characters an explanation needs after its marker

_SECRET_PARAM = re.compile(r"token|secret|passw|pwd|key|sig|auth|session|cookie|jwt|code|credential", re.IGNORECASE)
_HEADERS = re.compile(r"((?:authorization|proxy-authorization|set-cookie|cookie|x-api-key|x-wf-runner-secret)"
                      r"[\"']?\s{0,3}[:=]\s{0,3}[\"']?)(?!\[redacted\])[^\r\n\"']+", re.IGNORECASE)
_QUERY = re.compile(r"([?&#]([A-Za-z0-9_.\[\]-]{1,60})=)([^&#\s\"'<>)]+)")


def scrub(text: str, secrets=()) -> str:
    """Text safe to store: known secret values, header values, token-looking query parameters and secret shapes gone."""
    text = redact(str(text), [s for s in secrets if s])
    text = _HEADERS.sub(lambda m: m.group(1) + REDACTED, text)
    return _QUERY.sub(lambda m: m.group(1) + (REDACTED if _SECRET_PARAM.search(m.group(2)) else m.group(3)), text)


def safe_url(url: str, secrets=()) -> str:
    """A URL as the report keeps it: no user or password, no fragment, token-looking parameters blanked."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        query = urlencode([(k, REDACTED if _SECRET_PARAM.search(k) else v)
                           for k, v in parse_qsl(parts.query, keep_blank_values=True)], safe="[]")
        url = urlunsplit((parts.scheme, host, parts.path, query, ""))
    except ValueError:
        pass
    return cut(scrub(url, secrets), MAX_MESSAGE)


# --- the app's own log --------------------------------------------------------------------------

_BAD_LINE = re.compile(r"\b(error|errors|warn|warning|exception|critical|fatal|panic)\b|[A-Za-z]+(Error|Exception|Warning)\b"
                       r"|\" 5\d\d ", re.IGNORECASE)
_TRACEBACK = "Traceback (most recent call last)"
_STACK = re.compile(r"^(\s+|Caused by:|goroutine \d+)")


def log_entries(text: str) -> list[tuple[int, str, str]]:
    """The errors and warnings in a server's output as (offset, headline, whole block). A Python traceback is one entry,
    named by its last line, together with the error line that introduced it; any other error line takes the indented
    stack under it."""
    lines, offset = [], 0
    for line in text.splitlines(keepends=True):
        lines.append((offset, line.rstrip("\r\n")))
        offset += len(line.encode(errors="replace"))
    found, i = [], 0

    def traceback_at(i: int) -> tuple[list[str], int]:
        block, i = [lines[i][1]], i + 1
        while i < len(lines) and (lines[i][1].startswith((" ", "\t")) or not lines[i][1]):
            block.append(lines[i][1])
            i += 1
        if i < len(lines):  # the exception itself
            block.append(lines[i][1])
            i += 1
        return block, i

    while i < len(lines):
        at, line = lines[i]
        lead: list[str] = []
        if not line.startswith(_TRACEBACK) and _BAD_LINE.search(line) and i + 1 < len(lines) \
                and lines[i + 1][1].startswith(_TRACEBACK):
            lead, i = [line], i + 1
        if lines[i][1].startswith(_TRACEBACK):
            block, i = traceback_at(i)
            found.append((at, block[-1].strip(), "\n".join(lead + block)))
            continue
        if _BAD_LINE.search(line):
            block, i = [line], i + 1
            while i < len(lines) and _STACK.match(lines[i][1]):
                block.append(lines[i][1])
                i += 1
            found.append((at, line.strip(), "\n".join(block)))
            continue
        i += 1
    return found


# --- new, fixed, unchanged ----------------------------------------------------------------------

_ORIGIN = re.compile(r"\b(?:https?|wss?)://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?")
_VOLATILE = re.compile(r"0x[0-9a-fA-F]+|\b\d{4}-\d\d-\d\d[T ][\d:.,]+Z?|\[\d\d/\w{3}/\d{4}[^\]]*\]|\b\d{2}:\d\d:\d\d(?:[.,]\d+)?"
                       r"|\b\d{5,}\b|\b[0-9a-f]{16,}\b")


def same_error_key(entry: dict) -> tuple:
    """What makes an error in the base and one on the branch the same: not the port, the time, an address or a line
    number, which all differ between two runs. A server error is matched across the whole run, because a log can be
    written late; the others within their target."""
    message = _VOLATILE.sub("#", _ORIGIN.sub("", entry.get("message", "")))
    where = "" if entry["category"] == "server" else entry.get("target", "")
    return (entry["category"], entry.get("kind", ""), where, entry.get("method", ""), entry.get("status") or 0,
            " ".join(message.split()))


def classify(before: list[dict], after: list[dict]) -> list[dict]:
    """One row per distinct error, marked new (only on the branch), unchanged (both) or fixed (only on the base)."""
    def grouped(entries):
        out: dict[tuple, dict] = {}
        for e in entries:
            key = same_error_key(e)
            if key in out:
                out[key]["count"] += 1
                if e.get("viewport") and e["viewport"] not in out[key]["viewports"]:
                    out[key]["viewports"].append(e["viewport"])
            else:
                out[key] = {**{k: v for k, v in e.items() if k != "viewport"}, "count": 1,
                            "viewports": [e["viewport"]] if e.get("viewport") else []}
        return out

    was, now = grouped(before), grouped(after)
    rows = [{**e, "state": "unchanged" if k in was else "new"} for k, e in now.items()]
    rows += [{**e, "state": "fixed"} for k, e in was.items() if k not in now]
    order = {"new": 0, "fixed": 1, "unchanged": 2}
    return sorted(rows, key=lambda e: (order[e["state"]], e["category"]))[:MAX_ERRORS]


# --- in words -----------------------------------------------------------------------------------

def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def new_error_words(errors: list[dict]) -> list[str]:
    new = [e for e in errors if e["state"] == "new"]
    out = []
    for category, word in (("console", "new console error"), ("network", "failed request"), ("server", "new server log error"),
                           ("flow", "failed flow step")):
        n = sum(1 for e in new if e["category"] == category)
        if n:
            out.append(_plural(n, word))
    return out


def counts(report: dict) -> dict:
    shots = [s for t in report.get("targets", []) for s in t["shots"]]
    return {"new": sum(1 for e in report.get("errors", []) if e["state"] == "new"),
            "changed": sum(1 for s in shots if s["changed"]), "large": sum(1 for s in shots if s["large"]),
            "shots": len(shots)}


def wrong_app_words(wrong: dict) -> str:
    """What a check on the wrong app is called: it tested one app, and the ticket changes another."""
    pointed = " or ".join(wrong["pointed"])
    return (f"tested {wrong['tested']}, but this ticket changes {pointed}: that is not a check of the changed app, so it "
            "is not a pass")


def summary(report: dict) -> str:
    if report.get("wrong_app"):
        return wrong_app_words(report["wrong_app"])[:300]
    if report.get("status") in ("unavailable", "failed"):
        return f"could not run: {report.get('message', '')}"[:300]
    n = counts(report)
    parts = new_error_words(report.get("errors", [])) or ["no new errors"]
    if report.get("status") == "no_base":
        parts.append("not compared: the base app did not run")
    elif not n["changed"]:
        parts.append("no visual change")
    else:
        parts.append(f"{n['changed']} of {_plural(n['shots'], 'screenshot')} changed"
                     + (f", {n['large']} by a lot" if n["large"] else ""))
    return ", ".join(parts)


# --- the note on the ticket, and QA's approval ---------------------------------------------------

def note(report: dict, run_id: str) -> str:
    """The short record kept on the ticket; the whole report stays in the run's folder."""
    n = counts(report)
    return json.dumps({"id": report["id"], "run": run_id, "head": report["after"]["commit"],
                       "status": "wrong_app" if report.get("wrong_app") else report["status"],
                       "new": n["new"], "large": n["large"], "changed": n["changed"], "summary": summary(report),
                       "targets": [{"path": t["path"], "steps": t["steps"]} for t in report.get("targets", [])]},
                      sort_keys=True)


def read_note(detail: str | None) -> dict | None:
    try:
        value = json.loads(detail) if detail else None
    except ValueError:
        return None
    return value if isinstance(value, dict) and "id" in value and "status" in value else None


def marker(check_id: str) -> str:
    return f"Browser check {check_id} explained:"


def explained(check_id: str, comments: list[str]) -> bool:
    want = marker(check_id).lower()
    for body in comments:
        for line_number, line in enumerate(lines := body.splitlines()):
            if line.strip().lower().startswith(want):
                rest = line.strip()[len(want):] + " " + " ".join(lines[line_number + 1:])
                if len(" ".join(rest.split())) >= EXPLAIN_MIN:
                    return True
    return False


def refusal(checks: list[dict], comments: list[str], *, required: bool) -> str:
    """Why QA may not approve this commit yet, or "". `checks` are QA's check notes at this commit, oldest first;
    `comments` are QA's comments. `required` means the change touches the front end and the project has an app."""
    if not checks:
        return ("not approving: this change touches front-end files, so run browser_check on the pages it affects first"
                if required else "")
    completed = [c for c in checks if c["status"] in ("ok", "no_base")]
    if completed:
        open_ones = [c for c in completed if c["status"] == "no_base" or c.get("new") or c.get("large")]
    elif checks[-1]["status"] in ("failed", "wrong_app"):
        open_ones = [checks[-1]]
    else:
        open_ones = []  # no browser on this machine: the person is told, QA is not held up
    waiting = [c for c in open_ones if not explained(c["id"], comments)]
    if not waiting:
        return ""
    c = waiting[0]
    return (f"not approving: browser check {c['id']} found {c['summary']}. Fix it with request_changes, or if it is "
            f"expected, post_comment with a line starting '{marker(c['id'])}' that says why each new error or large "
            "change is expected, then approve again.")
