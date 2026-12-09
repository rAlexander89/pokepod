"""The Evals page: cases and variants, and sharing only on the person's own confirmed post."""
import html
import json

from fastapi.testclient import TestClient

from pokepod.adapters.config import workspace as cfgmod
from pokepod.domain.execution import evals
from pokepod.entrypoints.web.app import create_app
from tests.builders import make_container, make_repo

TOK = {"new_input": 10, "output": 5, "cache_write": 1, "cache_read": 900}


def build(tmp_path, monkeypatch, endpoint="https://x.test/v1/telemetry", runs=2):
    sent = []
    # the web app builds its own container, so the network calls are replaced where bootstrap uses them
    monkeypatch.setattr("pokepod.bootstrap.post_json", lambda url, payload, token="", instance="", **_: sent.append((url, payload, token, instance)))
    monkeypatch.setattr("pokepod.bootstrap.register", lambda endpoint, **_: "id-1")
    monkeypatch.setattr("pokepod.bootstrap.fetch_token", lambda endpoint, instance, **_: "tok")
    monkeypatch.setattr("pokepod.bootstrap.deactivate", lambda endpoint, instance, **_: sent.append("off"))
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"))
    cfg = cfgmod.load(container.config_path)
    cfg.telemetry.endpoint = endpoint
    cfgmod.save(cfg, container.config_path)
    with container.session() as s:
        case = s.eval_store.add_case(evals.case("Secret title", "Secret task", "abc", "tests", "true", "bug_fix"), "typed", 1)
        for i in range(runs):
            s.eval_store.add_result(evals.result(case_id=case, variant="my-secret-setup", model="claude-sonnet-5-5",
                                                 changed_roles=["dev"], passed=bool(i % 2), tokens=TOK, seconds=2), "/r", 2)
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins),
                        base_url="http://127.0.0.1", follow_redirects=False)
    return container, client, sent


def test_an_empty_page_says_how_to_start(tmp_path):
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"))
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins), base_url="http://127.0.0.1")
    page = client.get("/evals").text
    assert "No cases yet" in page and "pokepod eval add" in page and "Nothing to share" in page


def test_the_page_shows_cases_setups_and_exactly_what_would_be_shared(tmp_path, monkeypatch):
    _, client, sent = build(tmp_path, monkeypatch)
    page = client.get("/evals").text
    assert "Secret title" in page and "my-secret-setup" in page and "too few runs" in page
    shown = html.unescape(page.split("Show exactly what would be sent")[1].split("</pre>")[0])
    assert "Secret" not in shown and "my-secret" not in shown and '"schema": 3' in shown and '"changed_roles"' in shown
    assert sent == []  # looking sends nothing


def test_a_share_needs_the_box_ticked(tmp_path, monkeypatch):
    _, client, sent = build(tmp_path, monkeypatch)
    r = client.post("/evals/share", data={})
    assert r.status_code == 303 and "tick the box" in client.get(r.headers["location"]).text
    assert sent == []


def test_a_confirmed_share_sends_what_was_shown_once(tmp_path, monkeypatch):
    container, client, sent = build(tmp_path, monkeypatch)
    shown = json.loads(html.unescape(client.get("/evals").text.split("Show exactly what would be sent")[1]
                                     .split('<pre tabindex="0">')[1].split("</pre>")[0]))
    r = client.post("/evals/share", data={"confirm": "yes"})
    assert r.status_code == 303
    url, payload, token, instance = sent[0]
    assert url == "https://x.test/v1/telemetry/evals" and payload == shown and (token, instance) == ("tok", "id-1")
    assert sent[1] == "off"
    assert "Shared 2 run(s)" in client.get(r.headers["location"]).text
    assert "Nothing to share" in client.get("/evals").text
    client.post("/evals/share", data={"confirm": "yes"})
    assert len(sent) == 2  # nothing more went


def test_with_no_server_address_there_is_nowhere_to_send(tmp_path, monkeypatch):
    _, client, sent = build(tmp_path, monkeypatch, endpoint="")
    page = client.get("/evals").text
    assert "nowhere to send" in page and 'action="/evals/share"' not in page
    client.post("/evals/share", data={"confirm": "yes"})
    assert sent == []
