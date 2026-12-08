"""Model, predicted and used on the ticket and the sprint, from one source (issue 67)."""
from fastapi.testclient import TestClient

from pokepod.domain.execution.run_history import AgentRunRecord
from pokepod.domain.execution.usage import UsageRecord
from pokepod.entrypoints.web.app import create_app
from pokepod.entrypoints.web.viewmodels.prediction import sprint_tokens, ticket_tokens
from tests.builders import make_container, make_repo, payload, set_stage, sync, ticket

SONNET, HAIKU = "claude-sonnet-5-5", "claude-haiku-5-5"


def build(tmp_path):
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"))
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1"), ticket("ABC-2")]))
        set_stage(s.conn, "ABC-1", "done")
        row = s.prediction_store.add(key="ABC-1", nature="bug_fix", area="middleware", dev_model=HAIKU,
                                     prediction={"tokens": [{"model": HAIKU, "new_input": 100, "output": 100, "cache_write": 0, "cache_read": 9}]},
                                     setup={}, plan_at=1, at=2)
        for number, model in enumerate((HAIKU, SONNET)):
            path = f"/runs/ABC-1/dev-{number}/output.jsonl"
            s.agent_runs.record(AgentRunRecord("ABC-1", "in_dev", "dev", 10 + number, 0, False, path))
            container.usage_log().record(UsageRecord("dev", model, 100, 50, 7, 100, ticket="ABC-1", run_id=path))
        s.prediction_store.update(row, outcome="merged", difference=300, difference_pct=150.0,
                                  result={"tokens": [{"model": HAIKU, "new_input": 200, "output": 100, "cache_write": 200, "cache_read": 14}]})
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins),
                        base_url="http://127.0.0.1")
    return container, client


def test_a_ticket_names_its_model_and_both_models_it_used(tmp_path):
    _, client = build(tmp_path)
    page = client.get("/sprints/ticket/ABC-1").text
    head = page.split('class="thero"')[1].split("</section>")[0]
    assert f"Model: Dev · {SONNET} (was {HAIKU})" in head
    section = page.split('id="tokens"')[1]
    assert HAIKU in section and SONNET in section and "By model" in section
    assert "over by +150.0%" in section and 'href="/usage/ticket/ABC-1"' in section
    assert "not predicted yet" in client.get("/sprints/ticket/ABC-2").text.split('id="tokens"')[1]


def test_the_sprint_totals_are_the_sum_of_its_tickets_and_agree_with_each(tmp_path):
    container, client = build(tmp_path)
    with container.session() as s:
        table = sprint_tokens(s, [{"key": "ABC-1"}, {"key": "ABC-2"}])
        one = ticket_tokens(s, "ABC-1")["standing"]
    first = table["rows"][0]
    assert (first["key"], first["predicted"], first["used"], first["state"]) == ("ABC-1", one["predicted"], one["used"], "over")
    assert (one["predicted"], one["used"]) == (200, 500)
    assert (table["predicted"], table["used"], table["difference"], table["over"], table["under"]) == (200, 500, 300, 1, 0)
    assert table["all_used"] == sum(r["used"] for r in table["rows"])
    assert 'id="tokens"' in client.get("/board/sprints/101").text
