import json

from fastapi.testclient import TestClient

from pokepod.entrypoints.web.app import create_app
from tests.builders import make_container, make_repo, payload, sync, ticket


def test_a_person_can_download_every_prediction_and_see_what_sharing_would_send(tmp_path):
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"))
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins),
                        base_url="http://127.0.0.1")
    page = client.get("/settings/predictions").text
    assert "No records yet" in page and 'href="/settings/predictions"' in client.get("/settings").text
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1")]))
        row = s.prediction_store.add(key="ABC-1", nature="bug_fix", area="middleware", dev_model="claude-haiku-5-5",
                                     prediction={"tokens": [], "reasoning": "one line to fix"}, setup={}, plan_at=1, at=2)
        s.prediction_store.add(key="ABC-1", nature="bug_fix", area="middleware", dev_model="claude-haiku-5-5",
                               prediction={"tokens": []}, setup={}, plan_at=3, at=4)
        s.prediction_store.update(row, outcome="merged", result={"tokens": [], "explanation": "as expected"})
    assert "<b>2</b> records, 1 with an outcome" in client.get("/settings/predictions").text
    r = client.get("/settings/predictions.json")
    assert r.headers["content-disposition"] == 'attachment; filename="pokepod-predictions.json"'
    first, second = json.loads(r.text)["records"]
    assert (first["ticket_key"], first["outcome"], first["result"]["explanation"]) == ("ABC-1", "merged", "as expected")
    assert first["shared"]["nature"] == "bug_fix" and "ABC-1" not in json.dumps(first["shared"])
    assert "one line to fix" not in json.dumps(first["shared"]) and "shared" not in second
