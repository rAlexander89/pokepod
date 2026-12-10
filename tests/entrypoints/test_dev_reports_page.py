"""The Evals page counts what Dev said of each plan, and what git later showed of its lines; none of it is shared."""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from pokepod.adapters.persistence.sqlite.outcomes import SqliteOutcomes
from pokepod.domain.delivery import worklog
from pokepod.domain.execution import evals
from pokepod.entrypoints.web.app import create_app
from tests.application.test_dev_note import DONE, PLAN, SKIPPED, Branch, dev, in_dev


def page(container):
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins), base_url="http://127.0.0.1")
    return client.get("/evals").text


def test_the_evals_page_counts_dev_notes_beside_the_cases(tmp_path):
    container, _ = in_dev(tmp_path)
    assert "Dev has not recorded a note yet" in page(container)
    dev(container, lambda t: t.record_work([DONE, SKIPPED], "", "disagreed"), Branch())
    html = page(container)
    assert "Dev against the plan" in html and "Disagreed with the plan: 1" in html
    assert "Steps disagreed with" in html and "Notes recorded" in html
    assert "Dev's notes on real tickets" in html.replace("&#39;", "'")


def test_what_git_showed_is_a_hint_with_what_could_not_be_traced_beside_it(tmp_path):
    container, _ = in_dev(tmp_path)
    dev(container, lambda t: t.record_work([DONE, {"step": 2, "outcome": "done", "what": "banner"}], "", "followed"), Branch())
    with container.session() as s:
        store = SqliteOutcomes(s.conn)
        store.track("ABC-1", ["a" * 40], 1000, "followed", "claude-sonnet-5-5")
        store.add_check("ABC-1", 30, {"written": 100, "traced": 80, "unattributable": 20, "surviving": 60, "rewritten": 20,
                                      "fixes": 1}, "", 2000)
    html = page(container)
    assert "What became of Dev" in html and "75%" in html and "25%" in html and "Could not be traced" in html
    assert "a hint" in html and "claude-sonnet-5-5" in html and "pokepod outcomes check" not in html


def test_none_of_it_is_in_what_sharing_would_send(tmp_path):
    container, _ = in_dev(tmp_path)
    dev(container, lambda t: t.record_work([DONE, SKIPPED], "SECRET-note", "disagreed"), Branch())
    with container.session() as s:
        case = s.eval_store.add_case(evals.case("T", "B", "abc", "tests", "true", "bug_fix"), "typed", 1)
        s.eval_store.add_result(evals.result(case_id=case, variant="v", model="claude-sonnet-5-5", changed_roles=[], passed=True,
                                             tokens={"new_input": 1, "output": 1, "cache_write": 0, "cache_read": 0}, seconds=1,
                                             report="disagreed"), "/r", 2)
        sent = json.dumps(s.eval_preview())
        shared = json.dumps(worklog.public(worklog.latest(s.tickets.history("ABC-1"))))
    for text in (sent, shared):
        assert "disagreed" not in text and "SECRET-note" not in text and "better_way" not in text
    assert '"schema": 3' in sent


def test_the_ticket_report_reads_dev_notes_without_text(tmp_path):
    container, _ = in_dev(tmp_path)
    dev(container, lambda t: t.record_work([DONE, SKIPPED], "SECRET-note", "disagreed"), Branch())
    script = Path(__file__).resolve().parents[2] / "evals" / "ticket_report.py"
    with container.session() as s:
        s.conn.execute("insert into agent_run (key, stage, role, started_at, exit_code, timed_out, output_path) "
                       "values ('ABC-1', 'in_dev', 'dev', 1, 0, 0, ?)", (str(tmp_path / "none.jsonl"),))
        s.conn.commit()
    out = subprocess.run([sys.executable, str(script), str(container.db_path), "--json"], capture_output=True, text=True, check=True).stdout
    row = json.loads(out)[0]
    assert row["dev_overall"] == "disagreed" and row["steps_disagreed"] == 1 and row["planned_steps"] == 2
    assert "SECRET-note" not in out
    assert "disagreed" in subprocess.run([sys.executable, str(script), str(container.db_path)], capture_output=True, text=True).stdout
