"""The ticket page's output panel: its view model, its routes, and the cleaned up activity log."""
import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.builders import board_over, migrated, payload, set_stage, sync, ticket
from pokepod.adapters.config import workspace as cfgmod
from pokepod.adapters.persistence.sqlite.agent_runs import SqliteAgentRuns
from pokepod.bootstrap import Container
from pokepod.domain.execution.run_history import AgentRunRecord
from pokepod.entrypoints.web import activity
from pokepod.entrypoints.web.app import create_app
from pokepod.entrypoints.web.rendering import render_to_string
from pokepod.entrypoints.web.text import log_entry
from pokepod.entrypoints.web.viewmodels.run_output import RunEventsViewModel, RunOutputViewModel, changes

FIXTURE = (Path(__file__).parents[1] / "fixtures" / "output.jsonl").read_text()


class World:
    def __init__(self, tmp_path):
        self.root = tmp_path
        self.runs = tmp_path / "pp"
        self.db = migrated(tmp_path)
        with board_over(self.db) as b:
            sync(b.conn, payload(tickets=[ticket("ABC-1"), ticket("ABC-2")]))
            set_stage(b.conn, "ABC-1", "in_dev")
        cfg = tmp_path / "workflow.json"
        c = cfgmod.Config()
        c.agents.runs_dir = str(self.runs)
        cfgmod.save(c, cfg)
        self.container = Container(self.db, cfg)
        self.client = TestClient(create_app(config_path=cfg, db_path=self.db, webhook_token="t"))

    def run(self, run_id, text=FIXTURE, *, key="ABC-1", exit_code=None, stderr="", timed_out=False):
        """A run folder; with an exit code, its record too, as when the run has ended."""
        folder = self.runs / "runs" / key / run_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "output.jsonl").write_text(text)
        (folder / "stderr.log").write_text(stderr)
        if exit_code is not None or timed_out:
            role, started = run_id.rsplit("-", 1)
            with board_over(self.db) as b:
                SqliteAgentRuns(b.conn).record(AgentRunRecord(
                    key, "in_dev", role, int(started) + 40, exit_code, timed_out, str(folder / "output.jsonl")))
        return folder


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


@pytest.fixture
def running():
    """Agent runs going in this process, as the Run button starts them."""
    gate = threading.Event()

    def start(key, role="dev"):
        assert activity.start(f"{key} {role}", gate.wait, ticket=key, role=role, limit=5)

    yield start
    gate.set()
    deadline = time.time() + 5
    while activity.jobs() and time.time() < deadline:
        time.sleep(0.01)


def _now(role="dev"):
    return f"{role}-{int(time.time())}"


def test_a_ticket_with_no_runs_says_so(world):
    page = world.client.get("/sprints/ticket/ABC-1").text
    assert 'id="live-output"' in page and "No agent has run on this ticket yet" in page


def test_a_finished_run_shows_its_timeline_and_how_it_ended(world):
    world.run("dev-1000", exit_code=0)
    vm = RunOutputViewModel.load(world.container, "ABC-1")
    assert (vm.run.role, vm.run.stage, vm.run.state, vm.live) == ("dev", "in_dev", "ok", False)
    html = render_to_string(vm)
    for words in ("Run output", "I will read the billing code", "gateway: run_command", "refused", "gateway: move_ticket",
                  "Final result", "input 1,200", "rate_limit_event", "this is not json at all", "Open raw"):
        assert words in html, words
    assert "&lt;total&gt;" in html and "<total>" not in html
    assert "I will read the billing code" in world.client.get("/sprints/ticket/ABC-1").text


def test_earlier_runs_of_the_ticket_can_be_picked_and_other_tickets_are_not_listed(world):
    world.run("dev-1000", exit_code=0)
    world.run("pr_review-2000", '{"type":"assistant","message":{"content":[{"type":"text","text":"Reviewing."}]}}\n', exit_code=1,
              stderr="Traceback: boom <b>\nAPI error\n")
    world.run("qa-3000", key="ABC-2", exit_code=0)
    vm = RunOutputViewModel.load(world.container, "ABC-1")
    assert [r.run_id for r in vm.runs] == ["pr_review-2000", "dev-1000"] and vm.run.state == "failed" and not vm.pinned
    assert "API error" in vm.stderr and "boom &lt;b&gt;" in render_to_string(vm)
    earlier = RunOutputViewModel.load(world.container, "ABC-1", "dev-1000")
    assert earlier.run.role == "dev" and earlier.pinned and earlier.stderr == ""
    page = world.client.get("/sprints/ticket/ABC-1?run=dev-1000").text
    assert "I will read the billing code" in page and 'value="dev-1000" selected' in page
    assert RunOutputViewModel.load(world.container, "ABC-1", "qa-3000").run.run_id == "pr_review-2000"


def test_a_run_in_progress_is_followed_line_by_line(world, running):
    lines = FIXTURE.splitlines(keepends=True)
    running("ABC-1")
    folder = world.run(_now(), lines[0] + lines[1] + lines[2][:20])
    vm = RunOutputViewModel.load(world.container, "ABC-1")
    assert vm.live and not vm.expecting and [e["kind"] for e in vm.items] == ["start", "text"]
    assert "Live output" in render_to_string(vm) and 'data-live="1"' in render_to_string(vm)
    url = f"/sprints/ticket/ABC-1/output/{folder.name}"
    first = world.client.get(f"{url}?after={vm.end}").json()
    assert first == {"expecting": False, "html": "", "start": vm.end, "end": vm.end, "more": False, "live": True, "latest": folder.name}
    with (folder / "output.jsonl").open("a") as f:
        f.write(lines[2][20:] + lines[3])
    more = world.client.get(f"{url}?after={vm.end}").json()
    assert "/work/app/billing.py" in more["html"] and "def total" in more["html"] and more["live"] and more["end"] > vm.end


def test_when_the_run_ends_the_last_chunk_brings_the_new_heading_and_stderr(world):
    folder = world.run("dev-1000", '{"type":"assistant","message":{"content":[{"type":"text","text":"cut off"}]}}',
                       timed_out=True, stderr="killed")
    done = world.client.get(f"/sprints/ticket/ABC-1/output/{folder.name}?after=0").json()
    assert not done["live"] and "cut off" in done["html"] and "timed out" in done["head"] and "killed" in done["foot"]


def test_two_tickets_running_at_once_each_show_their_own_output(world, running):
    running("ABC-1")
    running("ABC-2", "qa")
    say = '{"type":"assistant","message":{"content":[{"type":"text","text":"%s"}]}}\n'
    world.run(_now("dev"), say % "work on one")
    world.run(_now("qa"), say % "work on two", key="ABC-2")
    one, two = (RunOutputViewModel.load(world.container, k) for k in ("ABC-1", "ABC-2"))
    assert (one.run.role, one.live, one.items[0]["text"]) == ("dev", True, "work on one")
    assert (two.run.role, two.live, two.items[0]["text"]) == ("qa", True, "work on two")


def test_a_job_with_no_folder_yet_is_awaited_and_an_old_unrecorded_run_is_not_live(world, running):
    world.run("dev-1000")
    running("ABC-1")
    vm = RunOutputViewModel.load(world.container, "ABC-1")
    assert vm.expecting and not vm.live and vm.run.state == "no result recorded"


def test_a_run_started_elsewhere_is_live_until_it_has_a_result(world):
    folder = world.run("dev-1000", FIXTURE.splitlines(keepends=True)[1])
    assert RunOutputViewModel.load(world.container, "ABC-1").live
    (folder / "output.jsonl").write_text(FIXTURE)
    assert not RunOutputViewModel.load(world.container, "ABC-1").live


def test_a_long_output_is_capped_with_load_earlier(world):
    say = '{"type":"assistant","message":{"content":[{"type":"text","text":"step %05d"}]}}\n'
    world.run("dev-1000", "".join(say % i for i in range(5000)), exit_code=0)
    vm = RunOutputViewModel.load(world.container, "ABC-1")
    assert len(vm.items) == 2000 and vm.start > 0 and vm.items[-1]["text"] == "step 04999"
    assert 'class="ro-earlier">' in render_to_string(vm)
    earlier = RunEventsViewModel.chunk(world.container, "ABC-1", "dev-1000", before=vm.start)
    assert "step 02999" in earlier["html"] and "step 03000" not in earlier["html"] and 0 < earlier["start"] < vm.start


def test_secrets_are_hidden_in_the_panel_the_raw_files_and_stderr(world, monkeypatch):
    monkeypatch.setenv("JIRA_API_TOKEN", "jira-top-secret-value")
    leak = "jira-top-secret-value ghp_abcdefghijklmnopqrstuvwxyz0123456789"
    line = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": leak}]}}) + "\n"
    world.run("dev-1000", line, exit_code=1, stderr=leak)
    base = "/sprints/ticket/ABC-1/output/dev-1000"
    seen = [world.client.get("/sprints/ticket/ABC-1").text, world.client.get(f"{base}?after=0").text]
    for name in ("output.jsonl", "stderr.log"):
        for query in ("", "?tail=1"):
            raw = world.client.get(f"{base}/raw/{name}{query}")
            assert raw.status_code == 200 and "[redacted]" in raw.text
            assert raw.headers["content-type"].startswith("text/plain") and raw.headers["x-content-type-options"] == "nosniff"
            seen.append(raw.text)
    assert not any("top-secret" in text or "ghp_abc" in text for text in seen)


@pytest.mark.parametrize("path", [
    "/sprints/ticket/ABC-1/output/..%2F..%2F..%2Fsecret", "/sprints/ticket/ABC-1/output/%2E%2E",
    "/sprints/ticket/ABC-1/output/%2E%2E/raw/output.jsonl", "/sprints/ticket/%2E%2E/output/dev-1000",
    "/sprints/ticket/ABC-1/output/dev-1000/raw/gateway.json", "/sprints/ticket/ABC-1/output/dev-1000/raw/..%2Fgateway.json",
    "/sprints/ticket/ABC-1/output/dev-1000/raw/%2E%2E", "/sprints/ticket/ABC-2/output/dev-1000/raw/output.jsonl"])
def test_a_path_parameter_cannot_leave_the_runs_directory(world, path):
    folder = world.run("dev-1000", exit_code=0)
    (folder / "gateway.json").write_text("the-gateway-secret")
    (world.root / "secret").write_text("the-outside-secret")
    got = world.client.get(path)
    assert "the-gateway-secret" not in got.text and "the-outside-secret" not in got.text
    assert got.status_code == 404 or 'data-run=""' in got.text


def test_the_panel_picker_ignores_a_run_id_that_is_a_path(world):
    world.run("dev-1000", exit_code=0)
    got = world.client.get("/sprints/ticket/ABC-1/output?run=../../secret")
    assert got.status_code == 200 and 'data-run="dev-1000"' in got.text


def test_the_live_stream_says_when_a_ticket_s_output_changed(world, running):
    running("ABC-1")
    assert changes(world.container, "ABC-1") == {"expecting": True, "runs": []}
    folder = world.run(_now(), "a\n")
    before = changes(world.container, "ABC-1")
    assert before == {"expecting": False, "runs": [[folder.name, "running", 2]]}
    assert changes(world.container, "ABC-1") == before and changes(world.container, "ABC-2") == {"expecting": False, "runs": []}
    with (folder / "output.jsonl").open("a") as f:
        f.write("b\n")
    assert changes(world.container, "ABC-1") != before
    with world.client.stream("GET", "/events?ticket=ABC-1") as r:
        for line in r.iter_lines():
            if '"type": "output"' in line:
                assert folder.name in line
                break


# --- the activity log ----------------------------------------------------------------------------------------------

def test_a_log_line_knows_its_ticket_and_role():
    assert log_entry("14:35:39  ABC-1: dev started") == {"time": "14:35:39", "text": "ABC-1: dev started", "ticket": "ABC-1", "role": "dev"}
    assert log_entry("14:35:39  ABC-1: pr_review finished (exit 0)")["role"] == "pr_review"
    assert log_entry("14:35:39  ABC-1: PR review agent started")["role"] == "pr_review"
    assert log_entry("14:35:39  ABC-1: Performance review agent started")["role"] == "perf_review"
    assert log_entry("14:35:39  ABC-1: PR agent finished")["role"] == "pr_agent"
    assert log_entry("14:35:39  the dev server restarted") == {"time": "14:35:39", "text": "the dev server restarted", "ticket": "", "role": ""}


def test_a_run_from_the_button_is_one_line_when_it_starts_and_one_when_it_ends():
    activity._state["log"] = []
    assert activity.start("ABC-7 dev", lambda: "(exit 0)", ticket="ABC-7", role="dev", limit=5)
    deadline = time.time() + 5
    while activity.jobs() and time.time() < deadline:
        time.sleep(0.01)
    entries = activity.snapshot()["entries"]
    assert [e["text"] for e in entries] == ["ABC-7: Dev agent started", "ABC-7: Dev agent finished (exit 0)"]
    from pokepod.entrypoints.web.viewmodels.pipeline import ActivityViewModel
    html = render_to_string(ActivityViewModel.load())
    assert 'data-ticket="ABC-7"' in html and '<span class="chip-txt">Dev</span>' in html


def test_the_agents_page_can_filter_the_log_to_one_ticket(world):
    assert 'id="logfilter"' in world.client.get("/agents").text
