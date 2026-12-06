"""Model usage: what one call used, and the per-agent audit built from many calls."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class UsageRecord:
    agent: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    run_id: str | None = None
    ticket: str | None = None
    duration_ms: int | None = None
    note: str | None = None
    created_at: int | None = None  # when the call was made, if not now


@dataclass(frozen=True)
class AgentAudit:
    agent: str
    calls: int
    avg_input: float
    avg_output: float
    total_input: int
    total_output: int
    cache_hit_ratio: float  # cache reads as a share of all input-side tokens


# --- tokens per agent run ---------------------------------------------------------------------

@dataclass(frozen=True)
class TokenUsage:
    """What one run used. `new_input` is input the provider's cache did not cover."""
    model: str
    new_input: int
    output: int
    cache_read: int = 0
    cache_write: int = 0

    @property
    def total_input(self) -> int:
        return self.new_input + self.cache_read + self.cache_write


@dataclass(frozen=True)
class RunUsage:
    """One agent run and its tokens. `tokens` is None when the run reported none, e.g. it was stopped for time."""
    key: str
    stage: str
    role: str
    at: int
    tokens: TokenUsage | None
    sprint: str = ""  # the id of the sprint the ticket was in when the run started; "" for none


@dataclass
class UsageTotal:
    name: str
    runs: int = 0
    uncounted: int = 0  # runs with no token count: the totals leave them out
    new_input: int = 0
    cache_read: int = 0
    cache_write: int = 0
    output: int = 0

    @property
    def total_input(self) -> int:
        return self.new_input + self.cache_read + self.cache_write

    def add(self, run: RunUsage) -> None:
        self.runs += 1
        if run.tokens is None:
            self.uncounted += 1
            return
        self.new_input += run.tokens.new_input
        self.cache_read += run.tokens.cache_read
        self.cache_write += run.tokens.cache_write
        self.output += run.tokens.output


def sprint_at(history: list[tuple[int, str | None, str | None]], current: str | None, at: int) -> str:
    """The sprint a ticket was in at a time, from its (when, from, to) sprint changes, oldest first. Before the first
    change on record it was where that change moved it from; with no changes it is where it is now."""
    if not history:
        return current or ""
    sprint = history[0][1]
    for when, _from, to in history:
        if when > at:
            break
        sprint = to
    return sprint or ""


def total(runs: list[RunUsage], name: str = "all") -> UsageTotal:
    out = UsageTotal(name)
    for run in runs:
        out.add(run)
    return out


def summarize(runs: list[RunUsage], by: Callable[[RunUsage], str]) -> list[UsageTotal]:
    """One total per group, the largest first."""
    groups: dict[str, UsageTotal] = {}
    for run in runs:
        name = by(run)
        groups.setdefault(name, UsageTotal(name)).add(run)
    return sorted(groups.values(), key=lambda g: (-(g.total_input + g.output), g.name))


def rounds(runs: list[RunUsage]) -> list[list[RunUsage]]:
    """One ticket's runs, oldest first, split into rounds. A new round starts each time dev picks the ticket up again
    after another agent has worked on it. A triage run does not count as another agent's turn."""
    out: list[list[RunUsage]] = []
    dev_ran, handed_off = False, False
    for run in sorted(runs, key=lambda r: r.at):
        if not out or (run.role == "dev" and handed_off):
            out.append([])
            dev_ran, handed_off = False, False
        out[-1].append(run)
        if run.role == "dev":
            dev_ran = True
        elif dev_ran and run.role != "triage":
            handed_off = True
    return out
