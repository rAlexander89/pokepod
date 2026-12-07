"""Tokens per agent run: recording them, backfilling old runs from their logs, and the breakdowns."""
import json
import sqlite3

from fastapi.testclient import TestClient

from tests.builders import migrated
from tests.fakes import MemoryUsageLog
from tests.application.test_agent_run import Runner, parts  # noqa: F401  (fixture)
from pokepod.adapters.runner.usage_logs import backfill
from pokepod.bootstrap import Container
from pokepod.domain.execution.agent_run import RunResult
from pokepod.domain.execution.run_history import AgentRunRecord
from pokepod.domain.execution.usage import RunUsage, TokenUsage, rounds, sprint_at, summarize
from pokepod.entrypoints.web.app import create_app


class CountingRunner(Runner):
    def run(self, request):
        self.requests.append(request)
        return RunResult(0, False, request.run_dir / "output.jsonl", None, TokenUsage("m1", 10, 20, 300, 40))


def test_a_run_records_its_tokens_against_the_agent_ticket_and_log(parts):  # noqa: F811
    _, svc, runs, _, _ = parts
    ledger = MemoryUsageLog()
    svc._usage, svc._runner = ledger, CountingRunner()
    svc.run("qa", "K-1", access=True, model="m")
    [rec] = ledger._rows
    assert (rec.agent, rec.ticket, rec.model) == ("qa", "K-1", "m1")
    assert (rec.input_tokens, rec.output_tokens, rec.cache_read_tokens, rec.cache_write_tokens) == (10, 20, 300, 40)
    assert rec.run_id == runs.runs_for("K-1")[0].output_path


def test_a_run_that_reports_no_tokens_records_none(parts):  # noqa: F811
    _, svc, *_ = parts
    svc._usage = ledger = MemoryUsageLog()
    svc.run("qa", "K-1", access=True, model="m")
    assert ledger._rows == []


def row(role, at, stage="s", key="K-1", tokens=(1, 2, 3, 4)):
    return RunUsage(key, stage, role, at, None if tokens is None else TokenUsage("m", *tokens))


def test_totals_count_cached_input_as_input_and_say_which_runs_have_no_count():
    groups = summarize([row("dev", 1), row("qa", 2), row("qa", 3, tokens=None)], lambda r: r.role)
    qa = next(g for g in groups if g.name == "qa")
    assert (qa.runs, qa.uncounted, qa.new_input, qa.cache_read, qa.cache_write) == (2, 1, 1, 3, 4)
    assert (qa.total_input, qa.output) == (8, 2)


def test_a_new_round_starts_each_time_dev_picks_the_ticket_up_again():
    runs = [row(r, i) for i, r in enumerate(["product", "dev", "dev", "pr_review", "qa", "triage", "dev", "qa", "qa"])]
    got = [[r.role for r in g] for g in rounds(list(reversed(runs)))]
    assert got == [["product", "dev", "dev", "pr_review", "qa", "triage"], ["dev", "qa", "qa"]]


def old_run(c, tmp_path, name, lines):
    log = tmp_path / f"{name}.jsonl"
    log.write_text("\n".join(json.dumps(x) for x in lines))
    with c.session() as s:
        s.agent_runs.record(AgentRunRecord("K-1", "ready_for_qa", "qa", 500, 0, False, str(log)))


def test_backfill_reads_old_logs_once_and_the_pages_show_them(tmp_path):
    db = migrated(tmp_path)
    c = Container(config_path=tmp_path / "workflow.json", db_path=db)
    old_run(c, tmp_path, "a", [{"type": "result", "duration_ms": 9, "modelUsage": {"m1": {}},
                               "usage": {"input_tokens": 5, "output_tokens": 7, "cache_read_input_tokens": 1000,
                                         "cache_creation_input_tokens": 200}}])
    old_run(c, tmp_path, "b", [{"type": "system"}])  # stopped before it reported
    assert backfill(c.usage_log()) == (1, 1)
    assert backfill(c.usage_log()) == (0, 1)
    runs = c.usage_log().run_usage()
    assert [r.tokens and r.tokens.total_input for r in runs] == [1205, None]
    assert runs[0].at == 500 and runs[0].stage == "ready_for_qa" and runs[0].tokens.model == "m1"

    web = TestClient(create_app(config_path=tmp_path / "workflow.json", db_path=db))
    page = web.get("/usage")
    assert page.status_code == 200 and "1,205" in page.text and "Ready for QA" in page.text and "ready_for_qa" not in page.text and "/usage/K-1" in page.text
    ticket = web.get("/usage/K-1")
    assert ticket.status_code == 200 and "Round 1" in ticket.text and "1,205" in ticket.text
    assert web.get("/usage/K-9").status_code == 404


def test_two_runs_that_share_one_log_are_counted_once(tmp_path):
    db = migrated(tmp_path)
    c = Container(config_path=tmp_path / "workflow.json", db_path=db)
    lines = [{"type": "result", "usage": {"input_tokens": 5, "output_tokens": 7}}]
    old_run(c, tmp_path, "a", lines)
    old_run(c, tmp_path, "a", lines)  # started in the same second: the second run overwrote the first one's log
    assert backfill(c.usage_log()) == (1, 0) and backfill(c.usage_log()) == (0, 0)
    runs = c.usage_log().run_usage()
    assert [r.tokens and r.tokens.output for r in runs] == [None, 7]


def test_a_run_belongs_to_the_sprint_its_ticket_was_in_when_it_ran():
    history = [(100, None, "1"), (200, "1", "2"), (300, "2", None)]
    assert [sprint_at(history, "9", at) for at in (150, 200, 250, 350)] == ["1", "2", "2", ""]
    assert sprint_at(history, "9", 50) == ""  # before it entered its first sprint
    assert sprint_at([(100, "1", "2")], "2", 50) == "1"  # older than the history: where it moved from
    assert sprint_at([], "9", 50) == "9" and sprint_at([], None, 50) == ""


def test_usage_is_totalled_per_sprint_and_a_carried_over_ticket_is_split(tmp_path):
    db = migrated(tmp_path)
    conn = sqlite3.connect(db)
    for sid, name in (("1", "Sprint one"), ("2", "Sprint two")):
        conn.execute("insert into sprint (id, board_id, name, state, synced_at) values (?, '1', ?, 'closed', 1)", (sid, name))
    for at, old, new in ((100, None, "1"), (600, "1", "2")):
        conn.execute("insert into ticket_event (ticket_key, at, actor, kind, from_value, to_value) "
                     "values ('K-1', ?, 'sync', 'sprint', ?, ?)", (at, old, new))
    conn.commit()
    c = Container(config_path=tmp_path / "workflow.json", db_path=db)
    for name, started, output in (("a", 500, 11), ("b", 700, 22)):
        log = tmp_path / f"{name}.jsonl"
        log.write_text(json.dumps({"type": "result", "usage": {"input_tokens": 1000 + output, "output_tokens": output}}))
        with c.session() as s:
            s.agent_runs.record(AgentRunRecord("K-1", "in_dev", "dev", started, 0, False, str(log)))
    backfill(c.usage_log())
    assert [(r.sprint, r.tokens.output) for r in c.usage_log().run_usage()] == [("1", 11), ("2", 22)]

    web = TestClient(create_app(config_path=tmp_path / "workflow.json", db_path=db))
    page = web.get("/usage").text
    assert "Sprint one" in page and "/usage/sprint/2" in page
    one = web.get("/usage/sprint/1")
    assert one.status_code == 200 and "Sprint one" in one.text and "1,011" in one.text and "1,022" not in one.text
    assert "Sprint two" in web.get("/usage/K-1").text
    ticket_rows = one.text.split("By ticket")[1].split("By agent")[0]
    assert "K-1" in ticket_rows and ">Dev<" in ticket_rows  # each ticket is broken down by agent
    assert web.get("/usage/sprint/9").status_code == 404
