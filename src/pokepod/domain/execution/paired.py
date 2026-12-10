"""Paired runs: one task worked down two paths, so the harness can be compared with plain Claude Code.

Both arms start from the same commit, in their own checkouts. The harness arm is Pokepod's agent set-up: its planner and
dev prompts, its tool grants and its notes. The naked arm is Claude Code given the task text and nothing of Pokepod's. Neither
pushes, opens a pull request or comments on a tracker.

Everything an arm is measured by goes through `measure`, one function for both, from the same facts: given the same
diff, the same numbers come out. What decides a pair is a person's blind verdict, given before the arms are named.

Nothing here leaves the machine. Sharing does not include paired runs.
"""

from __future__ import annotations

import json
import re
import statistics

from pokepod.domain.execution import evals, prediction

ARMS = ("harness", "naked")
LABELS = ("A", "B")
VERDICTS = ("harness", "naked", "equal")
JUDGE = ("pass", "partial", "fail")
STATUSES = ("queued", "running", "done", "failed")
QUALITY = (1, 2, 3, 4, 5)  # an optional score a person gives each arm with the verdict
SHARE_SCHEMA = 1
MAX_BATCH = 20  # paired runs in one post
MAX_CONCURRENT_TOTAL = 2   # agents live at once in one paired run
MAX_CONCURRENT_PER_ARM = 1  # and at most one from each arm: an arm's roles take turns
DEFAULT_PER_WEEK = 3
DEFAULT_TIMEOUT = 1800
MAX_PATCH = 400_000  # characters of a diff kept for the page and for adopting
MAX_SUMMARY = 6000
MAX_REASON = 2000


class PairedError(ValueError):
    """A paired run that cannot be made, or an answer that cannot be taken. The message says why."""


class LimitReached(PairedError):
    """One more agent would break the concurrency cap of a paired run."""


# --- the arms' order and the blind labels ---------------------------------------------------------------------------------

def order(draw: float) -> list[str]:
    """Which arm goes first when they take turns, from a random draw in [0, 1). Recorded with the run."""
    return list(ARMS) if draw < 0.5 else list(reversed(ARMS))


def labels(draw: float) -> dict[str, str]:
    """Which arm is shown as A and which as B, from a second, independent draw. Hidden until the verdict is in."""
    return {"A": "harness", "B": "naked"} if draw < 0.5 else {"A": "naked", "B": "harness"}


def scores_by_arm(given: dict | None, mapping: dict[str, str]) -> dict[str, int]:
    """The 1 to 5 scores a person gave A and B, as scores for the arms they stood for. A score that is not a whole number from
    1 to 5 is refused; one not given is left out."""
    out: dict[str, int] = {}
    for label, value in (given or {}).items():
        if value in (None, ""):
            continue
        if label not in mapping:
            raise PairedError("scores are for A and B")
        try:
            n = int(value)
        except (TypeError, ValueError):
            raise PairedError("a score is a whole number from 1 to 5") from None
        if n not in QUALITY:
            raise PairedError("a score is a whole number from 1 to 5")
        out[mapping[label]] = n
    return out


def verdict_arm(choice: str, mapping: dict[str, str]) -> str:
    """A person's choice (A, B or equal) as the arm it names."""
    c = choice.strip().upper() if choice else ""
    if c in LABELS:
        return mapping[c]
    if c == "EQUAL":
        return "equal"
    raise PairedError("choose A, B or equal")


# --- the concurrency cap --------------------------------------------------------------------------------------------------

def admit(live: dict[str, int], arm: str) -> str | None:
    """Why one more agent of `arm` may not go live now, or None. `live` is how many each arm has going."""
    if arm not in ARMS:
        raise PairedError(f"not an arm: {arm}")
    if live.get(arm, 0) >= MAX_CONCURRENT_PER_ARM:
        return f"the {arm} arm already has an agent running: its roles take turns"
    if sum(live.values()) >= MAX_CONCURRENT_TOTAL:
        return f"{MAX_CONCURRENT_TOTAL} agents are running in this paired run, the most it may have"
    return None


# --- what the claude stream says --------------------------------------------------------------------------------------------

def stream_stats(text: str) -> dict:
    """Turns, tool calls and cost from a run's stream-json output: what the result event reports, else counted from the
    events. Lines that are not JSON are skipped."""
    turns = tools = 0
    result: dict = {}
    for line in (text or "").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "assistant":
            turns += 1
            content = (event.get("message") or {}).get("content")
            if isinstance(content, list):
                tools += sum(1 for b in content if isinstance(b, dict) and b.get("type") == "tool_use")
        elif event.get("type") == "result":
            result = event
    n = result.get("num_turns")
    cost = result.get("total_cost_usd", result.get("cost_usd"))
    return {"turns": int(n) if isinstance(n, (int, float)) and not isinstance(n, bool) else turns, "tool_calls": tools,
            "cost_usd": round(float(cost), 4) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None}


# --- the diff ------------------------------------------------------------------------------------------------------------------

_TESTY = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$", re.I)
_TEST_DEF = re.compile(r"^\+\s*(def test_\w+|async def test_\w+|(it|test|describe)\(|func Test\w+|@Test\b|#\[test\])")
_PATH = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)+[\w.-]+|[\w-]+\.(?:py|js|jsx|ts|tsx|go|rs|rb|java|kt|swift|html|css|scss|md|json|ya?ml|toml|sql|sh))(?![\w/-])")


def is_test_path(path: str) -> bool:
    return bool(_TESTY.search(path))


def numstat(text: str) -> list[dict]:
    """`git diff --numstat` lines as [{path, added, removed}]. A binary file counts as one changed file and no lines."""
    files = []
    for line in (text or "").splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3 or not parts[2].strip():
            continue
        a, r, path = parts
        files.append({"path": path.strip(), "added": int(a) if a.isdigit() else 0, "removed": int(r) if r.isdigit() else 0})
    return files


def area(text: str) -> list[str]:
    """The folders a task's text points at: the directory of each file path it names, shortest first. Empty when the text
    names none, and then nothing can be said to be outside the area."""
    found = set()
    for m in _PATH.finditer(text or ""):
        p = m.group(1).strip("./")
        if "/" in p:
            found.add(p.rsplit("/", 1)[0] if "." in p.rsplit("/", 1)[1] else p)
        elif "." in p:
            found.add("")
    return sorted(found, key=lambda a: (len(a), a))


def outside_area(paths: list[str], folders: list[str]) -> list[str] | None:
    """The changed files outside the task's area (tests never count), or None when the task names no area."""
    if not folders:
        return None
    if "" in folders:  # a root-level file is named: the whole repo's top level is in the area, deeper files are not
        folders = [f for f in folders if f] + [""]
    return [p for p in paths if not is_test_path(p) and not any(
        (f == "" and "/" not in p) or (f and (p == f or p.startswith(f + "/"))) for f in folders)]


def added_tests(patch: str) -> int:
    """Test functions the diff adds, counted in test files. A new test file whose tests this cannot recognise counts as one."""
    current, count, fresh = "", 0, {}
    for line in (patch or "").splitlines():
        if line.startswith("diff --git "):
            current = line.rsplit(" b/", 1)[-1]
            continue
        if line.startswith("new file mode") and is_test_path(current):
            fresh[current] = 0
        if current and is_test_path(current) and _TEST_DEF.match(line):
            count += 1
            if current in fresh:
                fresh[current] += 1
    return count + sum(1 for n in fresh.values() if n == 0)


# --- the judge's word --------------------------------------------------------------------------------------------------------

_VERDICT = re.compile(r"(?im)^\W*verdict:\s*(pass|partial|fail)\b[ \t:.\-]*(.*)$")


def parse_judge(text: str | None) -> dict | None:
    """The last "Verdict: pass|partial|fail" line of the judge's closing message and the reason after it. None when it gave none."""
    found = _VERDICT.findall(text or "")
    if not found:
        return None
    word, reason = found[-1]
    return {"verdict": word.lower(), "reason": reason.strip()[:MAX_REASON]}


# --- the measure ---------------------------------------------------------------------------------------------------------------

def _count(value, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise PairedError(f"{name} must be a whole number")
    return value


def measure(facts: dict) -> dict:
    """What an arm is measured by. The same function runs for both arms, from the same kinds of facts:

    tokens (new_input, output, cache_write, cache_read), seconds, stream {turns, tool_calls, cost_usd}, files [{path, added,
    removed}], patch (the diff text), folders (the task's area), tests_passed (True/False/None), render {ok, detail}/None,
    judge {verdict, reason}/None, timed_out, exit_code, final (the closing message), roles (agent runs made).
    """
    tokens = {k: _count(int((facts.get("tokens") or {}).get(k, 0) or 0), f"tokens.{k}") for k in prediction.KINDS}
    files = list(facts.get("files") or [])
    paths = [f["path"] for f in files]
    out = outside_area(paths, list(facts.get("folders") or []))
    stream = facts.get("stream") or {}
    timed_out = bool(facts.get("timed_out"))
    exit_code = facts.get("exit_code")
    tests = facts.get("tests_passed")
    judge = facts.get("judge")
    return {
        "tokens": tokens, "tokens_total": evals.spent(tokens), "seconds": round(max(0.0, float(facts.get("seconds") or 0)), 1),
        "turns": int(stream.get("turns") or 0), "tool_calls": int(stream.get("tool_calls") or 0),
        "cost_usd": stream.get("cost_usd"), "agent_runs": int(facts.get("roles") or 0),
        "files_changed": len(files), "lines_added": sum(f["added"] for f in files), "lines_removed": sum(f["removed"] for f in files),
        "outside_area": None if out is None else len(out), "outside_files": [] if out is None else out[:20],
        "new_tests": added_tests(facts.get("patch") or ""),
        "tests_passed": None if tests is None else bool(tests),
        "render_ok": None if not facts.get("render") else facts["render"].get("ok"),
        "judge": None if not judge else judge.get("verdict"), "judge_reason": "" if not judge else judge.get("reason", ""),
        "timed_out": timed_out, "failed": exit_code not in (0, None) and not timed_out,
        "gave_up": timed_out or not files or (exit_code not in (0, None)),
        "report": evals.parse_report({"result": facts.get("final") or ""}),
    }


# --- what a person is shown, and the totals --------------------------------------------------------------------------------------

def ratio(a: float | int | None, b: float | int | None) -> float | None:
    """a / b, or None when either is missing or b is zero."""
    if a is None or b in (None, 0):
        return None
    return round(a / b, 2)


def summary(pairs: list[dict]) -> dict:
    """Totals over paired runs that finished: who won on the people's verdicts, the cost and time ratios (harness over naked,
    the median across pairs), how each arm did on the checks, and the same by kind of work and by app. A pair with no
    verdict yet is counted as undecided, not as a tie."""
    done = [p for p in pairs if p.get("status") == "done" and p.get("arms")]

    def wins(group: list[dict]) -> dict:
        v = [p.get("verdict") or "" for p in group]
        return {"pairs": len(group), "harness": v.count("harness"), "naked": v.count("naked"), "equal": v.count("equal"),
                "undecided": sum(1 for x in v if not x)}

    def ratios(group: list[dict], key: str) -> float | None:
        rs = [ratio(p["arms"]["harness"]["metrics"].get(key), p["arms"]["naked"]["metrics"].get(key)) for p in group
              if "harness" in p["arms"] and "naked" in p["arms"]]
        rs = [r for r in rs if r is not None]
        return round(statistics.median(rs), 2) if rs else None

    def checks(group: list[dict], arm: str) -> dict:
        ms = [p["arms"][arm]["metrics"] for p in group if arm in p["arms"]]
        tested = [m for m in ms if m["tests_passed"] is not None]
        return {"tests_passed": sum(1 for m in tested if m["tests_passed"]), "tests_checked": len(tested),
                "judge": {w: sum(1 for m in ms if m["judge"] == w) for w in JUDGE}, "gave_up": sum(1 for m in ms if m["gave_up"])}

    def block(group: list[dict]) -> dict:
        return {**wins(group), "cost_ratio": ratios(group, "tokens_total"), "time_ratio": ratios(group, "seconds"),
                "harness_checks": checks(group, "harness"), "naked_checks": checks(group, "naked")}

    by_nature: dict[str, list[dict]] = {}
    by_app: dict[str, list[dict]] = {}
    for p in done:
        by_nature.setdefault(p.get("nature") or "other", []).append(p)
        by_app.setdefault(p.get("app") or "(none)", []).append(p)
    return {**block(done), "by_nature": {k: block(v) for k, v in sorted(by_nature.items())},
            "by_app": {k: block(v) for k, v in sorted(by_app.items())}, "enough": len([p for p in done if p.get("verdict")]) >= evals.MIN_RUNS}


def export(pairs: list[dict]) -> dict:
    """The JSON a person can take away for analysis: every pair with both arms' numbers and the verdict. It holds the task
    title and the verdict reason, so it is for the person's own use and is never sent anywhere by Pokepod."""
    return {"schema": 1, "pairs": [{
        "id": p["id"], "source": p["source"], "ref": p["ref"], "title": p["title"], "nature": p["nature"], "app": p["app"],
        "start": p["start"], "order": p["order"], "labels": p["labels"], "status": p["status"], "verdict": p["verdict"],
        "verdict_reason": p["verdict_reason"], "adopted_arm": p["adopted_arm"], "adopted_key": p["adopted_key"],
        "peak_live": p["peak_live"], "arms": {a: {"status": r["status"], "metrics": r["metrics"]} for a, r in p["arms"].items()},
    } for p in pairs], "summary": summary(pairs)}


_VERSION = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,3}$")


def _arm_public(arm: dict, score: int | None) -> dict:
    m = arm["metrics"]
    cost = m.get("cost_usd")
    return {
        "tokens": {k: int(m["tokens"].get(k, 0)) for k in prediction.KINDS},
        "cost_usd": None if cost is None else round(float(cost), 4), "seconds": round(float(m.get("seconds") or 0), 1),
        "turns": int(m.get("turns") or 0), "tool_calls": int(m.get("tool_calls") or 0),
        "files_changed": int(m.get("files_changed") or 0), "lines_added": int(m.get("lines_added") or 0),
        "lines_removed": int(m.get("lines_removed") or 0),
        "tests_passed": m.get("tests_passed"), "render_ok": m.get("render_ok"),
        "qa_passed": None if not m.get("judge") else m["judge"] == "pass",
        "capped": bool(m.get("capped")), "gave_up": bool(m.get("gave_up")), "quality": score,
    }


def public(pairs: list[dict], version: str) -> dict:
    """What sharing sends for paired runs that finished. Numbers, booleans and words from the lists in this file: no task text, title,
    ticket key, diff, summary, reason, file name, repo or app name, path or other free text. The server works out the ratios."""
    ready = [p for p in pairs if p.get("status") == "done" and all(
        p["arms"].get(a, {}).get("status") == "done" and p["arms"][a].get("metrics") for a in ARMS)]
    if not ready:
        raise PairedError("nothing to share")
    shown = version if _VERSION.match(version or "") else "0.0.0"
    runs = []
    for p in ready[:MAX_BATCH]:
        scores = p.get("quality") or {}
        runs.append({
            "nature": p["nature"] if p["nature"] in evals.NATURES else "other",
            "model": p["model"] if p.get("model") in prediction.MODELS else "other", "version": shown,
            "verdict": p["verdict"] if p.get("verdict") in VERDICTS else None,
            **{a: _arm_public(p["arms"][a], scores.get(a) if scores.get(a) in QUALITY else None) for a in ARMS}})
    return {"schema": SHARE_SCHEMA, "runs": runs}


def week_start(now: float) -> int:
    """The start of the 7 days before `now`: paired runs started since then count against the weekly cap."""
    return int(now) - 7 * 86400


def may_start(enabled: bool, per_week: int, started_this_week: int) -> str | None:
    """Why a paired run may not start now, or None."""
    if not enabled:
        return "paired runs are off. They cost about twice a normal run: turn them on in Evals > Paired runs."
    if started_this_week >= max(1, int(per_week)):
        return f"{started_this_week} paired runs started in the last 7 days; the weekly cap is {max(1, int(per_week))}."
    return None
