"""The decisions, with no I/O: when to look, which pull requests need a review, what a diff's lines are, and what a
model's answer may contain."""

from __future__ import annotations

import json
import re

REASONS = {"rerequested": "Your review was requested again", "requested": "Your review was requested",
           "unreviewed": "Open and not reviewed yet"}
VERDICTS = {"APPROVE": "Approve", "REQUEST_CHANGES": "Request changes", "COMMENT": "Comment, without blocking"}
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
MAX_FINDINGS = 40
MAX_BODY = 4000


def within_hours(hour: int, start: int, end: int) -> bool:
    """From `start` o'clock up to, not including, `end` o'clock."""
    return start <= hour < end


def _human(login: str, author: str) -> bool:
    return bool(login) and login != author and not login.endswith("[bot]")


def candidate(pr: dict, me: str, requested: set[int]) -> str:
    """Why this open pull request wants a review from `me`: a key of REASONS, or "" when it does not. `requested` holds
    the numbers whose review is asked of me, directly or through a team."""
    author = (pr.get("author") or {}).get("login", "")
    if pr.get("isDraft") or author == me:
        return ""
    reviews = [(r.get("author") or {}).get("login", "") for r in pr.get("reviews") or []]
    if pr["number"] in requested:
        return "rerequested" if me in reviews else "requested"
    return "" if any(_human(login, author) for login in reviews) else "unreviewed"


def parse_diff(text: str) -> list[dict]:
    """[{path, lines: [[kind, old, new, text]]}] from a unified diff. `kind` is "@", "+", "-" or " "."""
    files: list[dict] = []
    current: dict | None = None
    old = new = old_left = new_left = 0
    for line in text.split("\n"):
        if old_left > 0 or new_left > 0:  # inside a hunk: the counts say where it ends, not the line's first character
            kind = line[:1] or " "
            if kind == "\\":
                continue
            if kind == "+":
                current["lines"].append(["+", None, new, line[1:]])
                new, new_left = new + 1, new_left - 1
            elif kind == "-":
                current["lines"].append(["-", old, None, line[1:]])
                old, old_left = old + 1, old_left - 1
            else:
                current["lines"].append([" ", old, new, line[1:]])
                old, new, old_left, new_left = old + 1, new + 1, old_left - 1, new_left - 1
            continue
        if line.startswith("diff --git "):
            current = {"path": line.rsplit(" b/", 1)[-1].strip('"'), "lines": []}
            files.append(current)
        elif current is not None and line.startswith("+++ b/"):
            current["path"] = line[6:].rstrip("\t")
        elif current is not None and (match := HUNK.match(line)):
            old, new = int(match[1]), int(match[3])
            old_left = int(match[2] if match[2] is not None else 1)
            new_left = int(match[4] if match[4] is not None else 1)
            current["lines"].append(["@", None, None, line])
    return files


def render_for_model(files: list[dict], limit: int) -> tuple[str, list[str]]:
    """The diff with each line labeled by the number a comment would be posted on (R new file, L removed line), and the
    files left out because they did not fit within `limit` bytes."""
    parts, left_out, size = [], [], 0
    for f in files:
        rows = [f"=== {f['path']}"]
        for kind, old, new, text in f["lines"]:
            rows.append(text if kind == "@" else f"L{old} -{text}" if kind == "-" else f"R{new} {kind}{text}")
        block = "\n".join(rows)
        if size + len(block.encode()) > limit:
            left_out.append(f["path"])
            continue
        size += len(block.encode())
        parts.append(block)
    return "\n\n".join(parts), left_out


def anchored(files: list[dict], path: str, side: str, line: int) -> bool:
    """Whether GitHub will take a comment there: the line has to be part of the diff."""
    for f in files:
        if f["path"] == path:
            return any(kind != "@" and ((side == "LEFT" and kind == "-" and old == line)
                                        or (side == "RIGHT" and kind != "-" and new == line))
                       for kind, old, new, _ in f["lines"])
    return False


def parse_review(text: str, files: list[dict]) -> dict:
    """{summary, verdict, findings} from the model's answer. Raises ValueError when there is no usable answer. A finding
    on a line that is not in the diff is kept, marked unplaced, so it goes in the review's summary instead."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("the reviewer did not answer in the expected form")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise ValueError("the reviewer's answer has no list of findings")
    findings = []
    for raw in data["findings"][:MAX_FINDINGS]:
        if not isinstance(raw, dict) or not str(raw.get("body", "")).strip():
            continue
        path, side = str(raw.get("path", "")), "LEFT" if raw.get("side") == "LEFT" else "RIGHT"
        line = raw.get("line") if isinstance(raw.get("line"), int) else 0
        findings.append({"path": path, "side": side, "line": line, "placed": anchored(files, path, side, line),
                         "blocking": raw.get("severity") == "blocking", "body": str(raw["body"]).strip()[:MAX_BODY]})
    verdict = str(data.get("verdict", "")).upper()
    if verdict not in VERDICTS:
        verdict = "COMMENT"
    if any(f["blocking"] for f in findings):
        verdict = "REQUEST_CHANGES"
    return {"summary": str(data.get("summary", "")).strip()[:MAX_BODY], "verdict": verdict, "findings": findings}


SIGNATURE = "\n\n_Drafted with Claude Code and approved by me._"


def review_body(summary: str, findings: list[dict], verdict: str, head: str) -> dict:
    """The one request that posts a review. `findings` are those the person kept, with their edited text."""
    def words(f: dict) -> str:
        return f["body"] if f["blocking"] else "Non-blocking: " + f["body"]

    placed = [f for f in findings if f["placed"]]
    loose = [f for f in findings if not f["placed"]]
    body = summary.strip()
    if loose:
        body += "\n\n" + "\n".join(f"- {f['path']}: {words(f)}" if f["path"] else f"- {words(f)}" for f in loose)
    if not body and verdict != "APPROVE":
        body = "See the comments on the diff."
    return {"commit_id": head, "event": verdict, "body": (body + SIGNATURE).strip(),
            "comments": [{"path": f["path"], "line": f["line"], "side": f["side"], "body": words(f)} for f in placed]}
