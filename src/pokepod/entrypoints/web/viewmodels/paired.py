"""The Paired runs pages: the list with totals, one run shown blind until the person gives a verdict, and the settings."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from pokepod.application.execution import eval_share
from pokepod.domain.execution import paired
from pokepod.entrypoints.web.viewmodels.base import ViewModel

SHOWN_PATCH = 60_000


def _patch_text(path: str) -> str:
    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return ""
    return text[:SHOWN_PATCH] + ("\n... (cut)" if len(text) > SHOWN_PATCH else "")


@dataclass
class PairedListViewModel(ViewModel):
    template = "paired.html"
    active = "runs"
    message: str = ""
    pairs: list = field(default_factory=list)
    totals: dict = field(default_factory=dict)
    enabled: bool = False
    per_week: int = paired.DEFAULT_PER_WEEK
    started_this_week: int = 0
    max_total: int = paired.MAX_CONCURRENT_TOTAL
    unshared: int = 0
    can_send: bool = False

    @classmethod
    def load(cls, container, message: str = "") -> "PairedListViewModel":
        s = container.settings()
        with container.session() as session:
            pairs = session.paired_store.all()
            now = int(container.clock())
            week = session.paired_store.started_since(paired.week_start(now))
            unshared = eval_share.paired_count(session.paired_store, container.pokepod_version())
        rows = [{"id": p["id"], "title": p["title"], "nature": p["nature"], "status": p["status"], "verdict": p["verdict"],
                 "adopted": p["adopted_arm"], "note": p["note"], "created_at": p["created_at"]} for p in pairs]
        return cls(message=message, pairs=rows, totals=paired.summary(pairs), enabled=s.paired_runs, per_week=s.paired_per_week,
                   started_this_week=week, unshared=unshared, can_send=bool(s.telemetry_endpoint))


@dataclass
class PairedDetailViewModel(ViewModel):
    template = "paired_detail.html"
    active = "runs"
    message: str = ""
    pair: dict = field(default_factory=dict)
    revealed: bool = False
    blind: list = field(default_factory=list)  # A and B, with only what does not say which is which
    arms: list = field(default_factory=list)  # after the verdict: each arm by its real name, with all its numbers
    keys: list = field(default_factory=list)
    scores: dict = field(default_factory=dict)

    @classmethod
    def load(cls, container, pair_id: int, message: str = "") -> "PairedDetailViewModel | None":
        with container.session() as session:
            pair = session.paired_store.get(pair_id)
            keys = [r["key"] for r in session.queries.pipeline_rows()] if pair else []
        if pair is None:
            return None
        revealed = bool(pair["verdict"])
        done = pair["status"] == "done"
        blind = []
        for label in ("A", "B"):
            arm = pair["arms"].get(pair["labels"].get(label, ""), {})
            m = arm.get("metrics") or {}
            blind.append({"label": label, "status": arm.get("status", ""), "patch": _patch_text(arm.get("patch_path") or ""),
                          "tests": m.get("tests_passed"), "judge": m.get("judge"), "files": m.get("files_changed"),
                          "added": m.get("lines_added"), "removed": m.get("lines_removed")})
        arms = []
        if revealed:
            for name in paired.ARMS:
                arm = pair["arms"].get(name, {})
                label = next((k for k, v in pair["labels"].items() if v == name), "")
                arms.append({"name": name, "label": label, "status": arm.get("status", ""), "metrics": arm.get("metrics") or {},
                             "summary": arm.get("summary", ""), "error": arm.get("error", ""), "waited": arm.get("waited", 0)})
        return cls(message=message, pair={**pair, "arms_done": done}, revealed=revealed, blind=blind, arms=arms, keys=keys[:200],
                   scores=pair["quality"])


def as_json(container) -> str:
    with container.session() as session:
        return json.dumps(paired.export(session.paired_store.all()), indent=2)
