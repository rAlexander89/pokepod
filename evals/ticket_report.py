"""What each ticket cost, and how much of the planners' digging the developer used.

    python evals/ticket_report.py path/to/pokepod.sqlite [--json]

Read only. It reads the run records, each run's transcript (output.jsonl) and Dev's record of its work against the plan: its
overall word (followed, better way, found a bug, disagreed), how many plan steps it called not needed, and how many it disagreed with. Nothing is sent anywhere, and the output
names files and ticket keys from your repo, so keep it on your machine.

These are signals, not verdicts: a file a planner read and dev never opened may still have settled a design question.
Use them to pick which tickets a judge, or you, should look at.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import defaultdict
from pathlib import Path

PLANNERS = ("intake", "product", "staff", "estimator")
READS = ("Read",)
EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
SEARCHES = ("Grep", "Glob")


def transcript(path: Path) -> dict:
    """One run: the files it read and edited (relative to where it ran), its searches, its turns and its cost."""
    seen = {"read": set(), "edited": set(), "searches": 0, "turns": 0, "usd": None, "found": path.is_file()}
    if not seen["found"]:
        return seen
    cwd = ""
    with path.open(errors="replace") as lines:
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "system" and event.get("subtype") == "init":
                cwd = str(event.get("cwd") or "").rstrip("/")
            if event.get("type") == "result":
                seen["usd"], seen["turns"] = event.get("total_cost_usd"), event.get("num_turns") or 0
            message = event.get("message")
            for block in (message.get("content") if isinstance(message, dict) else None) or []:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                name, target = block.get("name"), str((block.get("input") or {}).get("file_path") or "")
                if cwd and target.startswith(cwd + "/"):
                    target = target[len(cwd) + 1:]
                if name in READS and target:
                    seen["read"].add(target)
                elif name in EDITS and target:
                    seen["edited"].add(target)
                elif name in SEARCHES:
                    seen["searches"] += 1
    return seen


def ticket_row(key: str, runs: list[dict]) -> dict:
    roles = defaultdict(lambda: {"runs": 0, "usd": 0.0, "unpriced": 0})
    planner_read, dev_read, dev_edited, searches = set(), set(), set(), 0
    for run in runs:
        role = roles[run["role"]]
        role["runs"] += 1
        if run["usd"] is None:
            role["unpriced"] += 1
        else:
            role["usd"] += run["usd"]
        if run["role"] in PLANNERS:
            planner_read |= run["read"]
            searches += run["searches"]
        elif run["role"] == "dev":
            dev_read |= run["read"]
            dev_edited |= run["edited"]
    total = sum(r["usd"] for r in roles.values())
    planning = sum(r["usd"] for name, r in roles.items() if name in PLANNERS)
    used = planner_read & (dev_read | dev_edited)
    return {
        "key": key, "usd": round(total, 2), "planning_usd": round(planning, 2),
        "planning_share": round(planning / total, 2) if total else None,
        "roles": {n: {**r, "usd": round(r["usd"], 2)} for n, r in sorted(roles.items())},
        "planner_files": len(planner_read), "planner_searches": searches,
        "planner_files_dev_used": len(used),
        "planner_files_unused": sorted(planner_read - used),
        "dev_files_edited": len(dev_edited),
        "dev_files_found_alone": sorted((dev_read | dev_edited) - planner_read),
        "missing_transcripts": sum(not r["found"] for r in runs),
    }


def dev_notes(conn) -> dict[str, dict]:
    """Per ticket, what Dev said of the plan: from the newest work_log and plan_steps notes. Only counts and one word."""
    latest: dict[tuple[str, str], dict] = {}
    for row in conn.execute("select ticket_key, kind, detail from ticket_event where kind in ('work_log', 'plan_steps') order by id"):
        try:
            data = json.loads(row["detail"] or "")
        except ValueError:
            continue
        if isinstance(data, dict):
            latest[(row["ticket_key"], row["kind"])] = data
    out = {}
    for key in {k for k, _ in latest}:
        did, planned = latest.get((key, "work_log")), latest.get((key, "plan_steps"))
        steps = (did or {}).get("steps", [])
        out[key] = {"dev_overall": (did or {}).get("overall") or None,
                    "planned_steps": len((planned or {}).get("steps", [])),
                    "steps_not_needed": sum(1 for x in steps if x.get("outcome") == "not_needed"),
                    "steps_disagreed": sum(1 for x in steps if x.get("outcome") in ("disagreed", "disagreed_done")),
                    "work_not_in_plan": sum(1 for x in steps if x.get("outcome") == "added")}
    return out


NO_NOTE = {"dev_overall": None, "planned_steps": 0, "steps_not_needed": 0, "steps_disagreed": 0, "work_not_in_plan": 0}


def report(db: Path) -> list[dict]:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    tickets: dict[str, list[dict]] = defaultdict(list)
    for row in conn.execute("select key, role, output_path from agent_run order by id"):
        tickets[row["key"]].append({"role": row["role"], **transcript(Path(row["output_path"]))})
    notes = dev_notes(conn)
    return [{**ticket_row(key, runs), **notes.get(key, NO_NOTE)} for key, runs in sorted(tickets.items())]


def table(rows: list[dict]) -> str:
    out = [f"{'ticket':10} {'cost $':>8} {'plan %':>6} {'QA runs':>7} {'planner read':>12} {'dev used':>8} "
           f"{'dev edited':>10} {'no log':>6} {'dev note':>12} {'not needed':>10}"]
    for r in rows:
        share = "-" if r["planning_share"] is None else f"{r['planning_share']:.0%}"
        out.append(f"{r['key']:10} {r['usd']:8.2f} {share:>6} {r['roles'].get('qa', {}).get('runs', 0):7} "
                   f"{r['planner_files']:12} {r['planner_files_dev_used']:8} {r['dev_files_edited']:10} "
                   f"{r['missing_transcripts']:6} {(r['dev_overall'] or '-'):>12} "
                   f"{(str(r['steps_not_needed']) + '/' + str(r['planned_steps'])) if r['planned_steps'] else '-':>10}")
    by_role: dict[str, list[float]] = defaultdict(lambda: [0, 0.0])
    for r in rows:
        for name, role in r["roles"].items():
            by_role[name][0] += role["runs"]
            by_role[name][1] += role["usd"]
    total = sum(v[1] for v in by_role.values()) or 1
    out.append("")
    out += [f"{name:12} {runs:4} runs  ${usd:8.2f}  {usd / total:4.0%}"
            for name, (runs, usd) in sorted(by_role.items(), key=lambda kv: -kv[1][1])]
    return "\n".join(out)


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    args.add_argument("db", type=Path)
    args.add_argument("--json", action="store_true", help="every field, including the file lists")
    given = args.parse_args()
    rows = report(given.db)
    print(json.dumps(rows, indent=2) if given.json else table(rows))
