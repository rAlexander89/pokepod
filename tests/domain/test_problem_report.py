from urllib.parse import parse_qs, urlparse

from pokepod.domain.workspace import problem_report as pr

SETUP = pr.diagnostics("0.0.1", "3.12.1", "macOS 15", {"rAlexander89/agents": "1.2"})


def text(url):
    q = parse_qs(urlparse(url).query)
    return q["title"][0], q["body"][0]


def test_nothing_is_ready_until_the_person_says_what_happened():
    assert pr.build("  ", "it works", "log", SETUP)["ready"] is False


def test_the_link_opens_a_new_issue_on_the_project_with_the_text_filled_in():
    out = pr.build("The board froze when I opened a ticket\nmore words", "it opens", "Traceback...", SETUP)
    assert out["url"].startswith("https://github.com/rAlexander89/pokepod/issues/new?")
    title, body = text(out["url"])
    assert title == "The board froze when I opened a ticket"
    assert "## What happened" in body and "Traceback..." in body and "Pocket Pod: 0.0.1" in body and "agents 1.2" in body
    assert body == out["body"] and not out["cut"]


def test_what_is_easy_to_leak_is_taken_out():
    dirty = ("mail me at jo.bloggs@example.com; file /Users/jo/work/app/x.py and /home/sam/y.py; "
             "clone https://jo:hunter2@github.com/a/b.git; see https://x.test/cb?token=abc123&page=2")
    out = pr.build(dirty, dirty, dirty, SETUP)["body"]
    for leak in ("jo.bloggs", "/Users/jo", "/home/sam", "hunter2", "abc123"):
        assert leak not in out
    assert "<email>" in out and "~/work/app/x.py" in out and "page=2" in out


def test_a_long_log_is_cut_from_the_front_and_the_link_says_so():
    log = "\n".join(f"line {i} " + "x" * 60 for i in range(400)) + "\nthe real error is here"
    out = pr.build("Run failed", "", log, SETUP)
    assert out["cut"] and len(out["url"]) <= pr.MAX_LINK
    _, body = text(out["url"])
    assert "the real error is here" in body and "cut at the start" in body and "line 0 " not in body
    assert "line 0 " in out["body"]  # the whole text is kept for pasting


def test_a_huge_what_still_gives_a_link_that_fits():
    for words in ("a" * 20000, "é" * 20000):  # a letter that is three characters in a link
        out = pr.build(words, words, words, SETUP)
        assert out["ready"] and len(out["url"]) <= pr.MAX_LINK


def test_the_title_is_one_short_line():
    out = pr.build("word " * 60, "", "", SETUP)
    assert "\n" not in out["title"] and len(out["title"]) <= pr.MAX_TITLE
