"""Sharing paired runs: numbers and categories only, previewed, one share at a time, and kind to a server that lacks the address."""
import json
import sqlite3
import urllib.error

from pokepod.adapters.persistence.sqlite import evals as evals_mod
from pokepod.adapters.persistence.sqlite import paired as paired_mod
from pokepod.application.execution import eval_share
from pokepod.domain.execution import paired

SECRETS = ["Fix the admin backdoor", "PROJ-77", "secrets/prod.env", "my-private-app", "because it was cleaner", "/Users/ryan/x"]


def metrics(extra=0):
    return {"tokens": {"new_input": 100 + extra, "output": 20, "cache_write": 5, "cache_read": 4000}, "tokens_total": 125 + extra,
            "cost_usd": 0.5, "seconds": 90.04, "turns": 7, "tool_calls": 12, "files_changed": 2, "lines_added": 30, "lines_removed": 4,
            "tests_passed": True, "render_ok": None, "judge": "pass", "capped": False, "gave_up": False,
            "outside_area": ["secrets/prod.env"], "new_tests": 1}


def stores(n=2, verdict=True):
    conn = sqlite3.connect(":memory:")
    for stmt in evals_mod.SCHEMA.split(";"):
        if stmt.strip():
            conn.execute(stmt)
    for stmt in paired_mod.SCHEMA.split(";"):
        if stmt.strip():
            conn.execute(stmt)
    store = paired_mod.SqlitePaired(conn)
    for i in range(n):
        pid = store.create(source="ticket", ref="PROJ-77", title=SECRETS[0], brief="the task secrets/prod.env", start="abc", nature="bug_fix",
                           app="my-private-app", test_cmd="make test", order=["harness", "naked"], labels={"A": "naked", "B": "harness"},
                           budget={}, now=1)
        for arm, extra in (("harness", 0), ("naked", 50)):
            store.set_arm(pid, arm, status="done", metrics=metrics(extra), summary=SECRETS[4], patch_path="/Users/ryan/x", run_dir="/Users/ryan/x")
        store.set_status(pid, "done", now=2)
        store.set_model(pid, "claude-sonnet-5-5")
        if verdict:
            store.set_verdict(pid, "harness", SECRETS[4], 3, {"harness": 4, "naked": 2})
    return evals_mod.SqliteEvals(conn), store


class Server:
    def __init__(self, missing=False):
        self.posts, self.missing = [], missing

    def post(self, url, payload, token, instance):
        if url.endswith("/paired") and self.missing:
            raise urllib.error.HTTPError(url, 404, "no", {}, None)
        self.posts.append((url, payload))


def go(ev, pr, server, report=None):
    return eval_share.share(store=ev, paired_store=pr, version="0.0.1", endpoint="https://x.test/v1/telemetry", post=server.post,
                            register=lambda e: "id", get_token=lambda e, i: "tok", deactivate=lambda e, i: None, now=lambda: 50.0,
                            report=report)


def test_the_preview_holds_numbers_and_categories_and_none_of_the_words():
    ev, pr = stores()
    posts = eval_share.preview(ev, pr, "0.0.1")
    text = json.dumps(posts)
    assert len(posts) == 1 and posts[0]["schema"] == 1 and len(posts[0]["runs"]) == 2
    for word in SECRETS + ["abc", "make test", "PROJ"]:
        assert word not in text, word
    run = posts[0]["runs"][0]
    assert set(run) == {"nature", "model", "version", "verdict", "harness", "naked"}
    assert run["verdict"] == "harness" and run["harness"]["quality"] == 4 and run["naked"]["quality"] == 2
    assert set(run["harness"]) == {"tokens", "cost_usd", "seconds", "turns", "tool_calls", "files_changed", "lines_added",
                                   "lines_removed", "tests_passed", "render_ok", "qa_passed", "capped", "gave_up", "quality"}
    assert run["harness"]["seconds"] == 90.0 and run["harness"]["qa_passed"] is True and run["harness"]["render_ok"] is None
    assert run["model"] == "claude-sonnet-5-5" and run["version"] == "0.0.1" and run["nature"] == "bug_fix"


def test_an_unknown_model_version_or_kind_is_sent_as_a_safe_word():
    ev, pr = stores(1)
    pr._conn.execute("update paired_run set model = 'my-private-model', nature = 'fix the admin backdoor'")
    out = paired.public(pr.all(), "1.2.3-secret")
    assert out["runs"][0]["model"] == "other" and out["runs"][0]["nature"] == "other" and out["runs"][0]["version"] == "0.0.0"


def test_runs_with_no_verdict_still_share_and_unfinished_ones_do_not():
    ev, pr = stores(1, verdict=False)
    assert eval_share.preview(ev, pr, "0.0.1")[0]["runs"][0]["verdict"] is None
    pid = pr.create(source="typed", ref="", title="t", brief="b", start="a", nature="docs", app="", test_cmd="", order=["harness", "naked"],
                    labels={"A": "harness", "B": "naked"}, budget={}, now=1)
    assert eval_share.paired_count(pr, "0.0.1") == 1 and pr.get(pid)["status"] == "queued"


def test_a_share_sends_to_its_own_address_once_and_marks_what_went():
    ev, pr = stores()
    server = Server()
    assert go(ev, pr, server) == 2
    assert [u for u, _ in server.posts] == ["https://x.test/v1/telemetry/paired"]
    assert all(p["shared_at"] == 50 for p in pr.all())
    assert go(ev, pr, Server()) == 0 and eval_share.preview(ev, pr, "0.0.1") == []


def test_a_server_without_the_address_keeps_the_runs_and_says_so_without_failing():
    ev, pr = stores()
    report = {}
    assert go(ev, pr, Server(missing=True), report) == 0
    assert report["paired_unavailable"] is True and all(p["shared_at"] is None for p in pr.all())
    assert eval_share.paired_count(pr, "0.0.1") == 2  # still there to share once the endpoint exists


def test_other_failures_are_reported_and_nothing_is_marked():
    ev, pr = stores()

    class Down(Server):
        def post(self, url, payload, token, instance):
            raise RuntimeError("503")

    try:
        go(ev, pr, Down())
    except Exception as e:
        assert "did not take" in str(e)
    assert all(p["shared_at"] is None for p in pr.all())


def test_more_than_the_batch_goes_in_several_posts():
    ev, pr = stores(paired.MAX_BATCH + 3)
    server = Server()
    assert go(ev, pr, server) == paired.MAX_BATCH + 3
    assert [len(p["runs"]) for _, p in server.posts] == [paired.MAX_BATCH, 3]


def test_scores_are_whole_numbers_from_one_to_five_for_a_or_b():
    m = {"A": "naked", "B": "harness"}
    assert paired.scores_by_arm({"A": "5", "B": ""}, m) == {"naked": 5}
    for bad in ({"A": 0}, {"A": 6}, {"A": "x"}, {"C": 3}):
        try:
            paired.scores_by_arm(bad, m)
            raise AssertionError(bad)
        except paired.PairedError:
            pass
