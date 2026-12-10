"""The Paired runs pages and commands: off by default, blind until a verdict, and the cap on agents said where it is set."""
import html
import json
import re
import subprocess
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from pokepod.adapters.config import workspace as cfgmod
from pokepod.domain.execution import paired
from pokepod.entrypoints.cli import main
from pokepod.entrypoints.web.app import create_app
from tests.builders import make_container, make_repo

METRICS = {"tokens": {"new_input": 100, "output": 20, "cache_write": 5, "cache_read": 40}, "tokens_total": 125, "cost_usd": 1.5,
           "seconds": 60.0, "turns": 9, "tool_calls": 14, "files_changed": 1, "lines_added": 3, "lines_removed": 1, "tests_passed": True,
           "render_ok": None, "judge": "pass", "capped": False, "gave_up": False, "timed_out": False, "outside_area": [],
           "new_tests": 0, "agent_runs": 1, "roles": ["dev"], "report": ""}


def build(tmp_path, enabled=False):
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"))
    if enabled:
        cfg = cfgmod.load(container.config_path)
        cfg.agents.paired_runs = True
        cfgmod.save(cfg, container.config_path)
    patches = {}
    with container.session() as s:
        pid = s.paired_store.create(source="typed", ref="", title="Say hello", brief="b", start="abc", nature="bug_fix", app="", test_cmd="true",
                                    order=["naked", "harness"], labels={"A": "harness", "B": "naked"}, budget={}, now=1)
        for arm, text in (("harness", "HARNESS-DIFF"), ("naked", "NAKED-DIFF")):
            f = tmp_path / f"{arm}.patch"
            f.write_text(text)
            s.paired_store.set_arm(pid, arm, status="done", metrics=METRICS, summary=f"{arm} closing words", patch_path=str(f), run_dir=str(tmp_path))
        s.paired_store.set_status(pid, "done", now=2, peak_live={"harness": 1, "naked": 1, "total": 2})
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins), base_url="http://127.0.0.1",
                        follow_redirects=False)
    return container, client, pid


def test_paired_runs_are_off_by_default_and_the_page_says_what_they_cost_and_the_agent_cap(tmp_path):
    container, client, _ = build(tmp_path)
    page = html.unescape(client.get("/evals/paired").text)
    assert "Allow paired runs" in page and "about double" in page and "2 agents live: one from each path" in page
    assert "count against your normal limit" in page and "Start (about double cost)" not in page
    r = client.post("/evals/paired/new", data={"title": "t", "brief": "b", "start": "main"})
    assert "Not started" in unquote(r.headers["location"]) and "are off" in unquote(r.headers["location"])


def test_turning_them_on_and_the_weekly_cap(tmp_path):
    container, client, _ = build(tmp_path)
    client.post("/evals/paired/settings", data={"enabled": "yes", "per_week": "2"})
    assert container.settings().paired_runs is True and container.settings().paired_per_week == 2
    assert "Start (about double cost)" in client.get("/evals/paired").text


def test_the_detail_page_is_blind_until_the_verdict_and_then_names_both(tmp_path):
    _, client, pid = build(tmp_path)
    page = html.unescape(client.get(f"/evals/paired/{pid}").text)
    assert "HARNESS-DIFF" in page and "NAKED-DIFF" in page
    assert "harness closing words" not in page and "1.50" not in page and "Tokens (new input" not in page
    assert not re.search(r"A\s*<span[^>]*>is", page) and "is the Pokepod harness" not in page
    r = client.post(f"/evals/paired/{pid}/verdict", data={"choice": "A", "score_A": "5", "score_B": "2", "reason": "clearer"})
    assert r.status_code == 303
    after = html.unescape(client.get(f"/evals/paired/{pid}").text)
    assert "is the Pokepod harness" in after and "is plain Claude Code" in after and "harness closing words" in after
    assert "Tokens (new input" in after and "125" in after
    again = client.post(f"/evals/paired/{pid}/verdict", data={"choice": "B"})
    assert "already" in unquote(again.headers["location"])


def test_the_list_shows_totals_and_a_json_export(tmp_path):
    _, client, pid = build(tmp_path)
    client.post(f"/evals/paired/{pid}/verdict", data={"choice": "A"})
    page = client.get("/evals/paired").text
    assert "Say hello" in page and "Too few judged runs" in page
    export = client.get("/evals/paired.json")
    assert export.status_code == 200 and json.loads(export.text)["pairs"][0]["verdict"] == "harness"


def test_the_ticket_page_offers_a_paired_run_only_when_they_are_on(tmp_path):
    container, client, _ = build(tmp_path, enabled=True)
    assert "paired_on" not in client.get("/evals/paired").text
    page = client.get("/evals").text
    assert "Paired runs" in page


@pytest.fixture
def home(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "s"], cwd=repo, check=True)
    monkeypatch.setenv("POKEPOD_DB", str(tmp_path / "p.sqlite"))
    monkeypatch.setenv("POKEPOD_CONFIG", str(tmp_path / "w.json"))
    assert main(["upgrade"]) == 0
    assert main(["link", "repo", "main", str(repo)]) == 0


def test_the_command_is_refused_while_paired_runs_are_off_and_spends_nothing(home, capsys):
    assert main(["eval", "paired", "run", "--title", "t", "--brief", "b", "--start", "main", "--yes"]) == 1
    assert "off" in capsys.readouterr().err
    assert main(["eval", "paired", "list"]) == 0 and "0 paired run(s)" in capsys.readouterr().out


def test_nobody_answering_the_cost_question_runs_nothing(home, capsys, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: (_ for _ in ()).throw(EOFError))
    assert main(["eval", "paired", "run", "--title", "t", "--brief", "b", "--start", "main"]) == 0
    out = capsys.readouterr().out
    assert "about double" in out and "not run" in out


def test_the_command_line_judges_blind_then_reveals(home, capsys):
    from pokepod.entrypoints.cli import _container
    import argparse
    c = _container(argparse.Namespace(db=None, repo=None))
    with c.session() as s:
        pid = s.paired_store.create(source="typed", ref="", title="Say hello", brief="b", start="abc", nature="bug_fix", app="", test_cmd="",
                                    order=["harness", "naked"], labels={"A": "naked", "B": "harness"}, budget={}, now=1)
        for arm in paired.ARMS:
            s.paired_store.set_arm(pid, arm, status="done", metrics=METRICS, summary="words", patch_path="", run_dir="")
        s.paired_store.set_status(pid, "done", now=2)
    assert main(["eval", "paired", "show", str(pid)]) == 0
    out = capsys.readouterr().out
    arms = [line for line in out.splitlines() if line.startswith("==")]
    assert "Blind" in out and len(arms) == 2 and not any(w in " ".join(arms) for w in ("harness", "naked", "tokens", "$"))
    assert main(["eval", "paired", "verdict", str(pid), "B", "--score-a", "2", "--score-b", "5"]) == 0
    assert "B was the harness" in capsys.readouterr().out
    assert main(["eval", "paired", "verdict", str(pid), "A"]) == 2
    assert main(["eval", "paired", "show", str(pid)]) == 0
    assert "== harness (B)" in capsys.readouterr().out
    assert main(["eval", "paired", "export"]) == 0 and json.loads(capsys.readouterr().out)["pairs"][0]["verdict"] == "harness"


def test_the_wired_lab_runs_both_paths_with_a_fake_runner_and_gives_every_place_back(tmp_path):
    """Through the real container: its checkouts, its store and the shared limit on agent runs. No model runs."""
    from types import SimpleNamespace

    from pokepod.application.harness.inflight import RUNS
    from pokepod.bootstrap import Overrides
    from pokepod.domain.execution.agent_run import RunResult

    class Fake:
        def __init__(self):
            self.roles = []

        def run(self, request):
            self.roles.append(request.role)
            (request.worktree / "app.txt").write_text("v2\n")
            request.run_dir.mkdir(parents=True, exist_ok=True)
            out = request.run_dir / "output.jsonl"
            out.write_text(json.dumps({"type": "result", "num_turns": 2, "total_cost_usd": 0.01}) + "\n")
            usage = SimpleNamespace(new_input=10, output=5, cache_write=1, cache_read=100, model="m")
            return RunResult(0, False, out, {"type": "result", "result": "Verdict: pass - ok\nOutcome: followed - yes"}, usage)

    fake = Fake()
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"), overrides=Overrides(agent_runner=fake))
    cfg = cfgmod.load(container.config_path)
    cfg.agents.paired_runs = True
    cfgmod.save(cfg, container.config_path)
    s = container.settings()
    with container.session() as session:
        lab = session.paired_lab(s)
        pid = lab.create(source="typed", ref="", title="Change app", brief="make app.txt say v2", start="main", test_cmd="true")
        pair = lab.run(pid, model="claude-sonnet-5-5", parallel=True)
    assert pair["status"] == "done" and sorted(fake.roles) == ["dev", "judge", "judge", "naked", "staff"]
    assert pair["peak_live"]["total"] <= 2 and pair["peak_live"]["harness"] == 1 and pair["peak_live"]["naked"] == 1
    assert all(pair["arms"][a]["metrics"]["files_changed"] == 1 for a in paired.ARMS)
    assert RUNS.running() == []  # every place under the normal limit was given back


def test_an_eval_case_can_be_the_task_of_a_paired_run(home, capsys):
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=next(iter([__import__("pathlib").Path(__import__("os").environ["POKEPOD_DB"]).parent / "repo"])),
                          capture_output=True, text=True).stdout.strip()
    assert main(["eval", "add", "--title", "Fix it", "--brief", "make it work", "--start", head, "--test-cmd", "true"]) == 0
    capsys.readouterr()
    assert main(["eval", "paired", "run", "--case", "1", "--yes"]) == 1  # off: refused, which proves the case was read first
    assert "are off" in capsys.readouterr().err
    assert main(["eval", "paired", "run", "--case", "9", "--yes"]) == 2
