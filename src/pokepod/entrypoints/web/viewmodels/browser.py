"""The ticket page's Browser check section: before and after screenshots of the last check, and what went wrong in it."""

from __future__ import annotations

from pokepod.domain.execution import browser_report
from pokepod.domain.shared import browser as rules
from pokepod.entrypoints.web.viewmodels.board import when

WHO = {"qa": "QA", "dev": "Dev", "harness": "PokeRun"}
TABLES = (("console", "Browser console"), ("network", "Network"), ("server", "App server log"), ("flow", "Flow steps"))
TONE = {"new": "bad", "fixed": "good", "unchanged": "neutral"}
MEDIA = {"png": "image/png", "json": "text/plain; charset=utf-8", "log": "text/plain; charset=utf-8"}


def _side(info: dict, name: str) -> str:
    return f"{name} ({info['ref']}, {info['commit'][:8]})"


def _where(error: dict) -> str:
    parts = [error.get("target") or "", error.get("step") or "", ", ".join(error.get("viewports") or [])]
    return " · ".join(p for p in parts if p)


def _what(error: dict) -> str:
    if error["category"] != "network":
        return error["message"]
    status = f" returned {error['status']}" if error.get("status") else f" {error.get('kind', '')}"
    took = f" after {error['duration_ms']} ms" if error.get("duration_ms") else ""
    return f"{error.get('method', 'GET')} {error['message']}{status}{took}"


def _targets(report: dict, base_url: str) -> tuple[list[dict], bool]:
    out, first = [], True
    for target in report["targets"]:
        changed, same = [], []
        for shot in target["shots"]:
            title = shot["viewport"] if shot["shot"] in ("page", "end") else f"{shot['viewport']} · {shot['shot']}"
            if not shot["changed"] and shot["before"] and shot["after"]:
                same.append(title)
                continue
            pct = ("not compared" if shot["pct"] is None and report["status"] == "no_base" else
                   "only on one side" if shot["pct"] is None else f"{shot['pct']:.2f}% changed")
            changed.append({"title": title, "pct": pct, "large": shot["large"], "open": first,
                            "width": rules.VIEWPORTS.get(shot["viewport"], (1280,))[0],
                            **{k: f"{base_url}/file/{shot[k]}" if shot.get(k) else "" for k in ("before", "after", "diff")}})
            first = False
        out.append({"label": target["label"], "shots": changed, "same": ", ".join(same)})
    return out, any(t["shots"] for t in out)


def browser_card(files, key: str, events: list[dict]) -> dict | None:
    """The newest check on the ticket, or None. `events` are the ticket's history, oldest first."""
    found = next(((e, n) for e in reversed(events) if e["kind"] == rules.NOTE
                  and (n := browser_report.read_note(e["detail"]))), None)
    if found is None:
        return None
    event, note = found
    report = files.browser_report(key, note["run"]) if note.get("run") else None
    if report is not None and report.get("id") != note["id"]:
        report = None
    bad = note["status"] == "ok" and note["new"]
    card = {"who": WHO.get(event["actor"], event["actor"]), "when": when(event["at"], "%b %d %H:%M"),
            "summary": note["summary"], "id": note["id"], "new_words": [], "message": "", "targets": [], "tables": [],
            "visual": False, "before": "", "after": "", "bundle": "", "run_url": "", "has_report": report is not None,
            "verdict": ({"unavailable": ("not run", "warn"), "failed": ("could not run", "bad"),
                         "no_base": ("not compared", "warn"), "wrong_app": ("wrong app", "bad")}.get(note["status"])
                        or (("new errors", "bad") if bad else ("large change", "warn") if note["large"] else
                            ("changed", "neutral") if note["changed"] else ("no visual change", "good")))}
    if report is None:
        return card
    base_url = f"/sprints/ticket/{key}/browser/{note['run']}"
    targets, visual = _targets(report, base_url)
    if note["status"] in ("unavailable", "failed"):
        targets, visual = [], False
    card.update(message=report["message"], targets=targets, visual=visual,
                new_words=browser_report.new_error_words(report["errors"]),
                before=_side(report["base"], "Before"), after=_side(report["after"], "After"),
                bundle=f"{base_url}/bundle.zip",
                run_url="" if event["actor"] == "harness" else f"/sprints/ticket/{key}?run={note['run']}#live-output")
    for category, title in TABLES:
        rows = [{"state": e["state"], "tone": TONE[e["state"]], "what": _what(e), "where": _where(e),
                 "source": f"{e['source']}:{e['line']}" if e.get("source") and e.get("line") is not None else e.get("source", ""),
                 "detail": e.get("detail", "") if "\n" in e.get("detail", "") else "", "count": e.get("count", 1)}
                for e in report["errors"] if e["category"] == category]
        if rows:
            card["tables"].append({"title": title, "rows": rows, "new": sum(1 for r in rows if r["state"] == "new")})
    return card


def browser_file(container, key: str, run_id: str, name: str):
    """(path, media type) of a check's file, or None."""
    path = container.run_output().browser_file(key, run_id, name)
    return None if path is None else (path, MEDIA[name.rsplit(".", 1)[1]])


def browser_bundle(container, key: str, run_id: str) -> bytes | None:
    return container.run_output().browser_bundle(key, run_id)
