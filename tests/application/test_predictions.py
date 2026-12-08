"""Token predictions over real SQLite and git: predicted after the plan, applied on approval, graded on merge."""
import itertools
import json
import threading
from dataclasses import replace

import pytest

from pokepod.bootstrap import Overrides
from pokepod.domain.execution import prediction as rules
from pokepod.domain.execution.agent_run import RunResult
from pokepod.domain.execution.usage import TokenUsage
from tests.builders import PROJECT_WITH_MERGED, git, make_container, make_repo, payload, set_stage, sync, ticket

SONNET, OPUS, HAIKU = "claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"
PREDICTED = [{"model": SONNET, "new_input": 100, "output": 100, "cache_write": 0, "cache_read": 5000}]


class Agents:
    def __init__(self):
        self.ran: list[tuple[str, str]] = []  # (role, model it was started on)
        self.prompts: dict[str, str] = {}
        self.switch_to: list[str] = []  # models the next dev runs ask for
        self.container = None

    def run(self, request):
        key, role = request.worktree.name, str(request.role)
        self.ran.append((role, request.model))
        self.prompts[role] = request.prompt
        request.run_dir.mkdir(parents=True, exist_ok=True)
        with self.container.session() as s:
            predictions = s.predictions(self.container.settings())
            if role in ("product", "staff"):
                s.tickets.add_comment(key, role, f"{role} plan")
                if role == "staff":
                    s.tickets.move_stage(key, "plan_review", role, "agreed")
            elif role == "estimator" and "Job 2" in request.prompt:
                predictions.explain(key, "QA sent it back once.")
            elif role == "estimator":
                predictions.record(key, nature="security_fix", area="middleware", dev_model=HAIKU, tokens=PREDICTED,
                                   reasoning="one check to replace")
            elif role == "dev" and self.switch_to:
                predictions.switch(key, self.switch_to.pop(0), "stuck on the token claim")
            elif role == "dev":
                (request.worktree / "change.txt").write_text(f"{len(self.ran)}\n")
                git(["add", "-A"], request.worktree)
                git(["commit", "-q", "-m", f"{key}: work"], request.worktree)
                s.tickets.move_stage(key, "pr_open", "dev", "ready")
        return RunResult(0, False, request.run_dir / "output.jsonl", None,
                         TokenUsage(request.model, 100, 50, 1000, 10))


class World:
    def __init__(self, tmp_path, **config):
        self.agents, self.sent, self.started, self.tokens, self.instances = Agents(), [], [], [], []
        self.ended = []
        ticking = itertools.count(1000)
        self.container = make_container(
            tmp_path, repo=make_repo(tmp_path / "repo"), clock=lambda: float(next(ticking)),
            overrides=Overrides(agent_runner=self.agents, telemetry_post=lambda url, body, token, instance: self.sent.append((url, body)),
                                telemetry_token=self.token, telemetry_register=self.register,
                                telemetry_deactivate=lambda url, instance: self.ended.append(instance)),
            **config)
        self.agents.container = self.container
        with self.container.session() as s:
            sync(s.conn, payload(projects=[PROJECT_WITH_MERGED], tickets=[ticket("ABC-1")]))
            set_stage(s.conn, "ABC-1", "in_refinement")

    def register(self, endpoint):
        self.instances.append(f"instance-{len(self.instances) + 1:020d}")
        return self.instances[-1]

    def token(self, endpoint, instance):
        self.tokens.append(instance)
        return f"token-{len(self.tokens):020d}"

    def do(self, fn):
        with self.container.session() as s:
            return fn(s)

    def run(self, role):
        return self.do(lambda s: s.passes(self.container.settings()).run_agent(role, "ABC-1"))

    def predictions(self, fn):
        return self.do(lambda s: fn(s.predictions(self.container.settings())))

    def rows(self):
        return self.do(lambda s: s.prediction_store.for_ticket("ABC-1"))

    def plan(self):
        self.run("product")
        self.run("staff")

    def approve(self, model=""):
        def go(s):
            s.plan_review().approve("ABC-1", confirm=True)
            s.predictions(self.container.settings()).choose("ABC-1", model)
        self.do(go)

    def merge(self):
        def go(s):
            s.tickets.record_note("ABC-1", "harness", "pr_ended", "merged")
            s.tickets.move_stage("ABC-1", "done", "harness", "merged")
        self.do(go)
        return self.predictions(lambda p: p.finalize())


def test_a_finished_plan_is_predicted_straight_away_and_dev_starts_on_the_predicted_model(tmp_path):
    w = World(tmp_path)
    w.plan()
    assert [r for r, _ in w.agents.ran] == ["product", "staff", "estimator"]
    row, = w.rows()
    assert (row["version"], row["nature"], row["area"], row["dev_model"], row["outcome"]) == (1, "security_fix", "middleware", HAIKU, "")
    assert row["setup"]["guardrails"]["plan_approval"] is True
    w.approve()
    w.run("dev")
    assert w.agents.ran[-1] == ("dev", HAIKU)


def test_the_person_s_choice_beats_the_prediction(tmp_path):
    w = World(tmp_path)
    w.plan()
    w.approve(OPUS)
    w.run("dev")
    assert w.agents.ran[-1] == ("dev", OPUS) and w.rows()[0]["chosen_model"] == OPUS


def test_dev_that_changes_model_goes_again_on_it_at_once_and_only_so_often(tmp_path):
    w = World(tmp_path)
    w.plan()
    w.approve()
    w.agents.switch_to = [SONNET, OPUS]
    w.run("dev")
    assert [m for r, m in w.agents.ran if r == "dev"] == [HAIKU, SONNET, OPUS]
    w.predictions(lambda p: p.switch("ABC-1", SONNET, "third"))
    with pytest.raises(rules.PredictionError, match="already changed model"):
        w.predictions(lambda p: p.switch("ABC-1", HAIKU, "fourth"))


def test_a_merge_grades_the_prediction_from_the_runs_and_leaves_the_predictor_s_own_tokens_out(tmp_path):
    w = World(tmp_path)
    w.plan()
    w.approve()
    w.run("dev")
    w.do(lambda s: s.tickets.move_stage("ABC-1", "in_dev", "pr_review", "fix the name"))
    w.run("dev")
    assert w.merge() == [("ABC-1", "merged")]
    row, = w.rows()
    result = row["result"]
    # two dev runs of 100 new + 50 output + 10 cache write each; the cache reads are kept but not counted
    assert (result["runs"], result["unmeasured_runs"], result["sent_back"], result["predictor_tokens"]) == (2, 0, 1, 160)
    assert result["tokens"] == [{"model": HAIKU, "new_input": 200, "output": 100, "cache_write": 20, "cache_read": 2000}]
    assert (row["outcome"], row["difference"], row["difference_pct"]) == ("merged", 120, 60.0)
    assert w.merge() == []  # graded once


def test_planning_again_keeps_the_old_row_without_a_difference_and_starts_a_new_version(tmp_path):
    w = World(tmp_path)
    w.plan()
    w.do(lambda s: s.plan_review().request_changes("ABC-1", "also cover the header"))
    w.plan()
    first, second = w.rows()
    assert (first["outcome"], first["difference"]) == ("replaced", None) and first["result"]["runs"] == 2
    assert (second["version"], second["outcome"]) == (2, "")


def test_a_closed_pull_request_is_recorded_and_a_reopened_one_is_open_again(tmp_path):
    w = World(tmp_path)
    w.plan()
    w.do(lambda s: s.tickets.record_note("ABC-1", "harness", "pr_ended", "closed"))
    w.predictions(lambda p: p.finalize())
    assert w.rows()[0]["outcome"] == "closed"
    w.do(lambda s: s.tickets.record_note("ABC-1", "harness", "pr_ended", "open"))
    w.predictions(lambda p: p.finalize())
    assert w.rows()[0]["outcome"] == "" and w.rows()[0]["difference"] is None


def test_the_loop_grades_a_merge_in_manual_mode_and_asks_why_once(tmp_path):
    w = World(tmp_path)

    class Now:
        def busy(self):
            return False

        def start(self, label, work):
            w.started.append(label)
            work()
            return True
    w.plan()
    w.do(lambda s: s.tickets.record_note("ABC-1", "harness", "pr_ended", "merged"))
    for _ in range(3):
        w.do(lambda s: s.cycle(w.container.settings(), Now()).run_once(jira_changed=False))
    assert w.started.count("token prediction for ABC-1") == 1
    assert w.rows()[0]["result"]["explanation"] == "QA sent it back once."
    assert w.sent == []  # nobody agreed to telemetry


def test_with_prediction_off_nothing_extra_runs_and_dev_uses_the_workflow_model(tmp_path):
    w = World(tmp_path, usage_prediction=False)
    w.plan()
    w.approve()
    w.run("dev")
    assert [r for r, _ in w.agents.ran] == ["product", "staff", "dev"] and w.rows() == []
    assert w.agents.ran[-1][1] == w.container.settings().model


@pytest.mark.parametrize("field,value,message", [
    ("nature", "the admin@acme.com bypass", "nature must be one of"), ("area", "src/auth.py", "area must be one of"),
    ("dev_model", "gpt-9", "allowed for dev"), ("tokens", [], "one entry per model"), ("reasoning", " ", "say why"),
    ("tokens", [{"model": SONNET, "new_input": -1}], "0 or more")])
def test_a_prediction_outside_the_lists_is_refused(tmp_path, field, value, message):
    w = World(tmp_path)
    given = {"nature": "bug_fix", "area": "api", "dev_model": SONNET, "tokens": PREDICTED, "reasoning": "r", field: value}
    with pytest.raises(rules.PredictionError, match=message):
        w.predictions(lambda p: p.record("ABC-1", **given))


def test_telemetry_is_only_what_finished_after_a_yes_and_only_to_a_set_address(tmp_path):
    w = World(tmp_path)
    w.plan()
    w.merge()
    send = lambda: w.do(lambda s: s.send_telemetry(w.container.settings()))
    assert send() == 0 and w.sent == []                     # not asked
    w.container.set_telemetry_consent(True)
    assert send() == 0                                       # agreed, but no address is set
    config = w.container.config()
    config.telemetry = replace(config.telemetry, endpoint="https://telemetry.example/v1")
    w.container.save_config(config)
    assert send() == 0 and w.sent == []                      # it finished before the yes
    w.do(lambda s: s.prediction_store.update(w.rows()[0]["id"], closed_at=10 ** 10))
    assert send() == 1 and send() == 0
    assert w.sent[0][0] == "https://telemetry.example/v1" and w.sent[0][1]["nature"] == "security_fix"


def test_the_payload_cannot_carry_text_from_the_ticket_or_a_private_model_name():
    secret = "ACME-412 admin@acme.com src/auth/middleware.py arn:aws:bedrock:us-east-1:123456789012:model/acme"
    row = {**rules.SAMPLE_ROW, "ticket_key": secret, "nature": secret, "area": secret, "outcome": secret, "dev_model": secret,
           "setup": {"x": secret},
           "prediction": {"reasoning": secret, "tokens": [{"model": secret, "new_input": 1, "output": 1, "cache_write": 1,
                                                           "cache_read": 1, "note": secret}]},
           "result": {"explanation": secret, "dev_model": secret, "tokens": [{"model": secret, "new_input": 2, "file": secret}]}}
    sent = json.dumps(rules.telemetry_payload(row))
    for piece in ("acme", "ACME", "middleware.py", "123456789012", "explanation", "reasoning", "ticket"):
        assert piece not in sent, piece
    sample = json.dumps(rules.telemetry_payload(rules.SAMPLE_ROW))
    assert "admin" not in sample and "claim" not in sample and "ACME" not in sample and "require_admin" not in sample


def test_only_https_leaves_the_machine():
    from pokepod.adapters.system.telemetry import post_json
    with pytest.raises(ValueError, match="https"):
        post_json("http://telemetry.example/v1", {})


def test_the_model_lists_offered_and_published_are_the_same():
    from pokepod import plugin_api
    assert plugin_api.MODELS == rules.MODELS


def test_staff_plans_on_the_next_model_each_round_and_stays_on_it_within_one(tmp_path):
    w = World(tmp_path)
    for round_of_changes in range(3):
        w.run("product")
        w.run("staff")
        w.do(lambda s: s.plan_review().request_changes("ABC-1", "again"))
    assert [m for r, m in w.agents.ran if r == "staff"] == [OPUS, SONNET, HAIKU]
    assert [r["plan_model"] for r in w.rows()] == [OPUS, SONNET, HAIKU]
    # what staff and product used for each plan is kept with that plan
    assert all(rules.counted(r["planning"]["tokens"]) == 320 for r in w.rows())
    # a second staff turn in the same round does not move on
    first = w.predictions(lambda p: p.starting("staff", "ABC-1"))
    assert w.predictions(lambda p: p.starting("staff", "ABC-1")) == first


def test_with_rotation_off_staff_plans_on_opus_and_with_prediction_off_on_the_workflow_model(tmp_path):
    w = World(tmp_path / "a", plan_model_rotation=False)
    w.plan()
    assert [m for r, m in w.agents.ran if r == "staff"] == [OPUS] and w.rows()[0]["plan_model"] == OPUS
    other = World(tmp_path / "b", usage_prediction=False)
    other.plan()
    assert [m for r, m in other.agents.ran if r == "staff"] == [other.container.settings().model]


def test_the_tokens_page_compares_planning_models_by_kind_of_ticket(tmp_path):
    from pokepod.entrypoints.web.viewmodels.prediction import by_planning_model
    w = World(tmp_path)
    w.plan()
    w.do(lambda s: s.plan_review().request_changes("ABC-1", "again"))
    w.plan()
    w.approve()
    w.run("dev")
    w.merge()
    opus, sonnet = sorted(w.do(by_planning_model), key=lambda g: g["model"])
    assert (opus["model"], opus["plans"], opus["merged"], opus["again"]) == (OPUS, 1, 0, 1)
    assert (sonnet["model"], sonnet["merged"], sonnet["nature"], sonnet["dev_models"]) == (SONNET, 1, "Security fix", HAIKU)


def test_what_is_sent_about_the_plan_is_its_model_cost_and_shape_never_its_words(tmp_path):
    w = World(tmp_path)
    w.plan()
    w.container.set_telemetry_consent(True)
    config = w.container.config()
    config.telemetry = replace(config.telemetry, endpoint="https://telemetry.example/v1")
    w.container.save_config(config)
    w.do(lambda s: s.plan_review().request_changes("ABC-1", "again"))
    w.plan()  # the first plan is replaced: that is sent too
    assert w.do(lambda s: s.send_telemetry(w.container.settings())) == 1
    body = w.sent[0][1]
    assert body["outcome"] == "replaced" and body["nature"] == "security_fix"
    assert body["plan"]["model"] == OPUS and body["plan"]["version"] == 1 and body["plan"]["tokens"]
    assert "staff plan" not in json.dumps(body)


def test_a_record_the_server_refuses_does_not_hold_up_the_next_one(tmp_path):
    from pokepod.application.execution.telemetry import send_pending
    rows = [{"id": i, "closed_at": 5, "telemetry_sent_at": None, "telemetry_token": ""} for i in (1, 2)]
    marked, posted = {}, []

    class Store:
        def with_outcome(self, *outcomes):
            return rows

        def open_rows(self):
            return []

        def instance_id(self):
            return "i" * 20

        def retired_ids(self):
            return []

        def update(self, row_id, **fields):
            if "telemetry_sent_at" in fields:
                marked[row_id] = fields["telemetry_sent_at"]

    def post(endpoint, body, token, instance):
        posted.append(body)
        if len(posted) == 1:
            raise rules.TelemetryRejected("400")

    sent = send_pending(store=Store(), consent="yes", consented_at=1, endpoint="https://x.example", post=post, now=lambda: 9,
                        get_token=lambda endpoint, instance: "t" * 20, register=lambda endpoint: "i" * 20, deactivate=lambda endpoint, instance: None)
    assert sent == 1 and marked == {1: -1, 2: 9}


class Busy:
    def busy(self):
        return True

    def start(self, label, work):
        return False


def one_pass(w):
    return w.do(lambda s: s.cycle(w.container.settings(), Busy()).run_once(jira_changed=False))


def test_a_server_that_hangs_or_fails_neither_holds_the_loop_nor_says_anything(tmp_path):
    w = World(tmp_path)
    w.plan()
    w.container.set_telemetry_consent(True)
    w.merge()
    release, tried, said = threading.Event(), [], []

    def post(url, body, token, instance):
        tried.append(url)
        release.wait(30)
        raise OSError("no route to host")

    w.container.overrides = replace(w.container.overrides, telemetry_post=post)
    w.container.log = type("Log", (), {"log": lambda self, message: said.append(message)})()
    one_pass(w)
    one_pass(w)  # the first send is still waiting: no second one is started
    assert not release.is_set()  # both passes returned while the server had not answered
    release.set()
    w.container._telemetry_thread.join(10)
    assert len(tried) == 1 and not [m for m in said if "telemetry" in m]
    assert w.rows()[0]["telemetry_sent_at"] is None  # kept, to go later


def test_broken_prediction_bookkeeping_never_stops_a_run_or_a_pass(tmp_path):
    w = World(tmp_path)
    w.do(lambda s: s.conn.execute("drop table token_prediction"))
    w.plan()
    one_pass(w)
    assert [r for r, _ in w.agents.ran] == ["product", "staff"]
    assert w.do(lambda s: s.tickets.get("ABC-1").stage) == "plan_review"


def test_a_record_that_cannot_be_built_does_not_hold_up_the_next_one(tmp_path):
    from pokepod.application.execution.telemetry import send_pending
    rows = [{"id": 1, "closed_at": 5, "telemetry_sent_at": None, "telemetry_token": "", "version": "not a number"},
            {"id": 2, "closed_at": 5, "telemetry_sent_at": None, "telemetry_token": ""}]
    marked = {}

    class Store:
        def with_outcome(self, *outcomes):
            return rows

        def open_rows(self):
            return []

        def instance_id(self):
            return "i" * 20

        def retired_ids(self):
            return []

        def update(self, row_id, **fields):
            if "telemetry_sent_at" in fields:
                marked[row_id] = fields["telemetry_sent_at"]

    sent = send_pending(store=Store(), consent="yes", consented_at=1, endpoint="https://x.example",
                        post=lambda url, body, token, instance: None, now=lambda: 9,
                        get_token=lambda endpoint, instance: "t" * 20, register=lambda endpoint: "i" * 20,
                        deactivate=lambda endpoint, instance: None)
    assert sent == 1 and marked == {2: 9}


def send(w):
    return w.do(lambda s: s.send_telemetry(w.container.settings()))


def test_a_token_is_asked_for_when_there_is_a_prediction_and_sent_with_its_record(tmp_path):
    w = World(tmp_path)
    w.plan()
    send(w)
    assert w.tokens == [] and w.rows()[0]["telemetry_token"] == ""  # no yes: the server is not contacted at all
    w.container.set_telemetry_consent(True)
    got = []
    w.container.overrides = replace(w.container.overrides, telemetry_post=lambda url, body, token, instance: got.append((token, body)))
    send(w)
    held = w.rows()[0]["telemetry_token"]
    assert held and len(w.tokens) == 1
    send(w)
    assert len(w.tokens) == 1  # one per prediction
    w.merge()
    assert send(w) == 1 and got[0][0] == held and held not in json.dumps(got[0][1])
    assert w.rows()[0]["telemetry_token"] == ""  # spent


def test_a_server_that_gives_no_token_is_silent_and_the_record_waits(tmp_path):
    w = World(tmp_path)
    w.plan()
    w.container.set_telemetry_consent(True)
    w.merge()
    posted = []

    def down(endpoint, instance):
        raise OSError("no route to host")

    w.container.overrides = replace(w.container.overrides, telemetry_token=down,
                                    telemetry_post=lambda url, body, token, instance: posted.append(token))
    assert send(w) == 0 and posted == [] and w.rows()[0]["telemetry_sent_at"] is None
    w.container.overrides = replace(w.container.overrides, telemetry_token=w.token)
    assert send(w) == 1 and len(posted) == 1


def test_a_token_that_ran_out_is_replaced_once(tmp_path):
    w = World(tmp_path)
    w.plan()
    w.container.set_telemetry_consent(True)
    send(w)  # takes a token
    w.merge()
    tried = []

    def post(url, body, token, instance):
        tried.append(token)
        if len(tried) == 1:
            raise rules.TelemetryRejected("400")

    w.container.overrides = replace(w.container.overrides, telemetry_post=post)
    assert send(w) == 1 and len(set(tried)) == 2


def test_this_copy_registers_once_the_first_time_it_shares(tmp_path):
    w = World(tmp_path)
    w.plan()
    send(w)
    assert w.instances == []  # no yes: no id is asked for
    w.container.set_telemetry_consent(True)
    send(w)
    w.merge()
    send(w)
    send(w)
    assert len(w.instances) == 1 and set(w.tokens) == {w.instances[0]}


def test_an_id_the_server_forgot_is_replaced_once_a_pass(tmp_path):
    w = World(tmp_path)
    w.plan()
    w.container.set_telemetry_consent(True)
    known = set()

    def token(endpoint, instance):
        if instance not in known:
            raise rules.TelemetryRejected("400")
        return "t" * 20

    w.container.overrides = replace(w.container.overrides, telemetry_token=token)
    send(w)  # a new id, refused: no second one in the same pass
    assert len(w.instances) == 1 and w.rows()[0]["telemetry_token"] == ""
    known.add(f"instance-{2:020d}")
    send(w)  # the stored id is refused, so one new one, which works
    assert len(w.instances) == 2 and w.rows()[0]["telemetry_token"] == "t" * 20


def test_the_id_is_asked_for_as_soon_as_sharing_is_on_even_with_nothing_to_send(tmp_path):
    w = World(tmp_path)
    assert w.do(lambda s: s.prediction_store.instance_id()) == ""  # off until the person says yes
    send(w)
    assert w.instances == []
    w.container.set_telemetry_consent(True)
    send(w)
    assert len(w.instances) == 1 and w.tokens == []


def test_turning_sharing_off_ends_the_id_and_a_new_yes_gets_a_new_one(tmp_path):
    w = World(tmp_path)
    w.plan()
    w.container.set_telemetry_consent(True)
    send(w)
    first = w.instances[0]
    w.container.set_telemetry_consent(False)
    assert w.rows()[0]["telemetry_token"] == "" and w.do(lambda s: s.prediction_store.instance_id()) == ""

    def offline(url, instance):
        raise OSError("no network")

    w.container.overrides = replace(w.container.overrides, telemetry_deactivate=offline)
    send(w)  # kept until the server can be told
    assert w.do(lambda s: s.prediction_store.retired_ids()) == [first]
    w.container.overrides = replace(w.container.overrides, telemetry_deactivate=lambda url, instance: w.ended.append(instance))
    send(w)
    send(w)
    assert w.ended == [first] and len(w.instances) == 1  # told once; nothing new while it is off
    w.container.set_telemetry_consent(True)
    send(w)
    assert len(w.instances) == 2 and w.instances[1] != first
