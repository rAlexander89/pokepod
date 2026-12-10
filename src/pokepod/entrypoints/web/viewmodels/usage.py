"""The token pages: totals, by agent, by step, by ticket, and one ticket round by round."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from pokepod.domain.delivery import worklog
from pokepod.domain.execution.usage import UsageTotal, rounds, summarize, total
from pokepod.entrypoints.web.pipeline import role_name, stage_name
from pokepod.entrypoints.web.viewmodels.prediction import by_planning_model, recent
from pokepod.entrypoints.web.viewmodels.base import ViewModel


def _by_ticket(runs: list) -> list:
    out = []
    for t in summarize([r for r in runs if r.key], lambda r: r.key):
        mine = [r for r in runs if r.key == t.name]
        out.append((t, len(rounds(mine)), summarize(mine, lambda r: role_name(r.role))))
    return out


def _by_sprint(runs: list, names: dict[str, str]) -> list:
    """(sprint id, total), each total named for its sprint. Runs outside any sprint have the id ""."""
    out = []
    for t in summarize(runs, lambda r: r.sprint):
        sprint = t.name
        t.name = names.get(sprint, f"sprint {sprint}") if sprint else "No sprint"
        out.append((sprint, t))
    return out


def work_numbers(s, runs: list, keys: set | None = None) -> dict | None:
    """Plan against work for the tickets that recorded one (all, or `keys`), with what each agent used on those runs."""
    if keys is None:
        keys = {r["key"] for r in s.queries.pipeline_rows()}
    found = {key: record for key in sorted(keys) if (record := worklog.latest(s.tickets.history(key)))}
    if not found:
        return None
    numbers = worklog.summarize(list(found.values()))
    spent = lambda t: t.total_input + t.output
    everything = spent(total(runs))
    cost = []
    for name, role in (("Intake", "intake"), ("Product", "product"), ("Staff", "staff"), ("Dev", "dev"),
                       ("QA planner", "qa_planner"), ("QA", "qa"), ("Work review", "retro")):
        t = total([r for r in runs if str(r.role) == role])
        if t.runs:
            share = spent(t) / everything if everything else 0
            cost.append({"name": name, "runs": t.runs, "tokens": spent(t), "share": share})
    numbers["cost"] = cost
    numbers["steps"] = {k: sum(c[k] for c in numbers["categories"])
                        for k in ("planned", "done", "changed", "not_needed", "added", "disagreed", "disagreed_done",
                                  "judged_not_needed")}
    rows = []
    for key, record in found.items():
        one = worklog.summarize([record])
        count = {k: sum(c[k] for c in one["categories"]) for k in ("planned", "not_needed", "added")}
        rows.append({"key": key, "verdict": (record.get(worklog.REVIEW) or {}).get("verdict"), **count,
                     "overall": (record.get(worklog.WORK) or {}).get("overall"),
                     "checks": one["qa"]["checks"], "failed": one["qa"]["failed"],
                     "tokens": spent(total([r for r in runs if r.key == key]))})
    numbers["tickets"] = sorted(rows, key=lambda r: -r["tokens"])
    return numbers


@dataclass
class UsageViewModel(ViewModel):
    template = "usage.html"
    active = "runs"
    overall: UsageTotal = field(default_factory=lambda: UsageTotal("all"))
    by_agent: list = field(default_factory=list)
    by_step: list = field(default_factory=list)
    by_ticket: list = field(default_factory=list)  # (total, number of rounds, totals by agent)
    by_sprint: list = field(default_factory=list)  # (sprint id, total)
    planning_models: list = field(default_factory=list)  # by kind of ticket and planning model
    predictions: list = field(default_factory=list)  # the newest token predictions against what was used
    work: dict | None = None  # plan against work, and the QA planner's record
    verdict_names: dict = field(default_factory=lambda: dict(worklog.VERDICTS))
    overall_names: dict = field(default_factory=lambda: dict(worklog.OVERALL))

    @classmethod
    def load(cls, container) -> "UsageViewModel":
        ledger = container.usage_log()
        runs = ledger.run_usage()
        with container.session() as s:
            predictions, planning = recent(s), by_planning_model(s)
            numbers = work_numbers(s, runs)
        return cls(
            work=numbers, predictions=predictions, planning_models=planning,
            overall=total(runs),
            by_sprint=_by_sprint(runs, ledger.sprint_names()),
            by_agent=summarize(runs, lambda r: role_name(r.role)),
            by_step=summarize(runs, lambda r: f"{stage_name(r.stage) if r.stage else 'outside a stage'} · {role_name(r.role)}"),
            by_ticket=_by_ticket(runs))


@dataclass
class TicketUsageViewModel(ViewModel):
    template = "usage_ticket.html"
    active = "runs"
    key: str = ""
    overall: UsageTotal = field(default_factory=lambda: UsageTotal("all"))
    by_agent: list = field(default_factory=list)
    rounds: list = field(default_factory=list)  # (number, total, [(when, run)])
    record: dict = field(default_factory=dict)  # this ticket's plan, work, QA plan and review
    work_words: dict = field(default_factory=lambda: {"categories": worklog.CATEGORIES, "verdicts": worklog.VERDICTS,
                                                      "overall": worklog.OVERALL})
    by_sprint: list = field(default_factory=list)

    @classmethod
    def load(cls, container, key: str) -> "TicketUsageViewModel | None":
        ledger = container.usage_log()
        runs = [r for r in ledger.run_usage() if r.key == key]
        if not runs:
            return None
        with container.session() as s:
            record = worklog.latest(s.tickets.history(key))
        return cls(
            record=record, key=key, by_sprint=_by_sprint(runs, ledger.sprint_names()), overall=total(runs), by_agent=summarize(runs, lambda r: role_name(r.role)),
            rounds=[(n, total(group), [(time.strftime("%b %d %H:%M", time.localtime(r.at)), r) for r in group])
                    for n, group in enumerate(rounds(runs), 1)])


@dataclass
class SprintUsageViewModel(ViewModel):
    template = "usage_sprint.html"
    active = "runs"
    name: str = ""
    overall: UsageTotal = field(default_factory=lambda: UsageTotal("all"))
    by_agent: list = field(default_factory=list)
    by_step: list = field(default_factory=list)
    by_ticket: list = field(default_factory=list)
    work: dict | None = None
    verdict_names: dict = field(default_factory=lambda: dict(worklog.VERDICTS))
    overall_names: dict = field(default_factory=lambda: dict(worklog.OVERALL))

    @classmethod
    def load(cls, container, sprint: str) -> "SprintUsageViewModel | None":
        ledger = container.usage_log()
        runs = [r for r in ledger.run_usage() if r.sprint == sprint]
        if not runs:
            return None
        with container.session() as s:
            numbers = work_numbers(s, runs, {r.key for r in runs if r.key})
        return cls(
            work=numbers, name=ledger.sprint_names().get(sprint, f"sprint {sprint}"), overall=total(runs),
            by_agent=summarize(runs, lambda r: role_name(r.role)),
            by_step=summarize(runs, lambda r: f"{stage_name(r.stage) if r.stage else 'outside a stage'} · {role_name(r.role)}"),
            by_ticket=_by_ticket(runs))
