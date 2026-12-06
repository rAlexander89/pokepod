"""Token counts for runs made before they were recorded, read from each run's stream-json log."""

from __future__ import annotations

import json
from pathlib import Path

from pokepod.domain.execution.usage import UsageRecord


def _final_event(path: Path) -> dict | None:
    final = None
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            final = event
    return final


def backfill(ledger) -> tuple[int, int]:
    """Record the tokens of every run that has none yet. Returns (recorded, left without a count). Safe to repeat."""
    recorded = missing = 0
    for run in ledger.unrecorded_runs():
        final = _final_event(Path(run["output_path"]))
        usage = final.get("usage") if final else None
        if not isinstance(usage, dict):
            missing += 1
            continue
        ledger.record(UsageRecord(
            run["role"], next(iter(final.get("modelUsage") or {}), "unknown"),
            int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)),
            int(usage.get("cache_read_input_tokens", 0)), int(usage.get("cache_creation_input_tokens", 0)),
            run_id=run["output_path"], ticket=run["key"], duration_ms=final.get("duration_ms"),
            note="backfilled from the run log", created_at=run["started_at"]))
        recorded += 1
    return recorded, missing
