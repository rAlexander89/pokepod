"""Report a problem: the page builds a GitHub issue to read and submit; nothing is sent from the app."""
import html
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from pokepod.entrypoints.web.app import create_app
from tests.builders import make_container, make_repo


def client(tmp_path):
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"))
    return TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins), base_url="http://127.0.0.1")


def test_the_form_shows_with_no_issue_until_something_is_said(tmp_path):
    page = client(tmp_path).get("/report").text
    assert "Report a problem" in page and "Preview the issue" in page and "Open it on GitHub" not in page


def test_the_preview_is_the_text_and_a_link_to_a_new_issue_on_the_project(tmp_path):
    page = client(tmp_path).get("/report", params={"what": "The board froze", "expected": "It opens", "detail": "Boom"}).text
    link = html.unescape(page.split('class="btn" href="')[1].split('"')[0])
    assert link.startswith("https://github.com/rAlexander89/pokepod/issues/new?")
    q = parse_qs(urlparse(link).query)
    assert q["title"] == ["The board froze"] and "Pocket Pod:" in q["body"][0] and "Boom" in q["body"][0]
    assert "public issue on github.com/rAlexander89/pokepod" in page


def test_private_things_are_taken_out_before_they_are_shown(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_API_TOKEN", "s3cr3t-token-value-123456")
    page = client(tmp_path).get("/report", params={
        "what": "It broke for jo@example.com", "detail": "/Users/jo/app/x.py failed with s3cr3t-token-value-123456"}).text
    assert "jo@example.com" not in page and "/Users/jo" not in page and "s3cr3t-token-value-123456" not in page
    assert "&lt;email&gt;" in page or "<email>" in page


def test_back_only_goes_to_a_page_of_this_app(tmp_path):
    c = client(tmp_path)
    assert 'href="/sprints/ticket/ABC-1"' in c.get("/report", params={"back": "/sprints/ticket/ABC-1"}).text
    for bad in ("https://evil.test/", "//evil.test/", "javascript:alert(1)"):
        assert "evil.test" not in c.get("/report", params={"back": bad}).text and "javascript:alert" not in c.get("/report", params={"back": bad}).text


def test_every_page_offers_it(tmp_path):
    assert 'href="/report"' in client(tmp_path).get("/settings").text
