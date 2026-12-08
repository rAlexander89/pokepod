"""The browser check's pure rules: what may be asked, hiding secrets, reading logs, new against fixed, QA's approval."""

import pytest

from pokepod.domain.execution import browser_report as report
from pokepod.domain.shared import browser


def test_a_target_is_a_path_with_known_steps_only():
    got = browser.targets(["search", {"path": "/a", "steps": [{"action": "fill", "selector": "#q", "value": "x"},
                                                              {"action": "press", "key": "Enter"}]}])
    assert got[0] == {"path": "/search", "steps": []} and got[1]["steps"][1] == {"action": "press", "key": "Enter"}


@pytest.mark.parametrize("bad", [
    [], "nope", ["//evil.example/x"], ["/a b"], ["\\\\evil"], [{"path": "/a", "run": "rm -rf ."}],
    [{"path": "/a", "steps": [{"action": "evaluate", "script": "fetch('//x')"}]}],
    [{"path": "/a", "steps": [{"action": "click", "selector": "#a", "script": "x"}]}],
    [{"path": "/a", "steps": [{"action": "goto", "path": "//evil.example"}]}],
    [{"path": "/a", "steps": [{"action": "press", "key": "a; rm"}]}],
    [{"path": "/a", "steps": [{"action": "screenshot", "name": "../../x"}]}],
    [{"path": "/a", "steps": [{"action": "click", "selector": "#a"}] * 16}],
    [f"/{i}" for i in range(9)],
])
def test_anything_else_is_refused(bad):
    with pytest.raises(browser.BadTarget):
        browser.targets(bad)


def test_a_person_writes_one_target_a_line_and_reads_it_back():
    text = "/search | fill #q = two flats | press Enter | wait_for .r | screenshot results\n\n/about"
    got = browser.parse_lines(text)
    assert [browser.target_line(t) for t in got] == [text.split("\n")[0], "/about"]
    assert browser.parse_lines("  ") == []
    with pytest.raises(browser.BadTarget):
        browser.parse_lines("/a | shell ls")


def test_front_end_is_found_by_extension_or_the_repos_own_globs():
    assert browser.touches_front_end(["src/app.py", "web/Button.tsx"])
    assert not browser.touches_front_end(["src/app.py", "README.md"])
    assert browser.touches_front_end(["ui/pages/home.py"], ["ui/*"])


def test_secrets_are_hidden_wherever_they_sit():
    secret = "FAKESECRET1234567890"
    for text in (f"Authorization: Bearer {secret}", f"cookie: sid={secret}; other=1", f"GET /x?access_token={secret}&q=1",
                 f"Set-Cookie: a={secret}", f"password={secret}", f"the value {secret} alone"):
        assert secret not in report.scrub(text, [secret] if "alone" in text else []), text
    url = report.safe_url(f"http://user:{secret}@127.0.0.1:1/x?token={secret}&page=2#t={secret}")
    assert secret not in url and "page=2" in url


def test_a_traceback_is_one_entry_named_by_its_exception():
    log = ("starting\nERROR:root:request failed\nTraceback (most recent call last):\n  File \"a.py\", line 1\n    boom()\n"
           "ValueError: bad price\nok line\nWARNING low disk\nTypeError: x is undefined\n    at render (app.js:3)\n")
    entries = report.log_entries(log)
    assert [e[1] for e in entries] == ["ValueError: bad price", "WARNING low disk", "TypeError: x is undefined"]
    assert "request failed" in entries[0][2] and "app.js:3" in entries[2][2]
    assert report.log_entries("GET / 200\nlistening\n") == []


def err(message, category="console", **more):
    return {"category": category, "kind": "error", "message": message, "target": "/", "viewport": "desktop", **more}


def test_errors_are_new_fixed_or_unchanged_whatever_the_port_or_time():
    before = [err("http://127.0.0.1:5001/a.js broke at 12:00:01"), err("old"), err("http://127.0.0.1:5001/x", "network", status=404)]
    after = [err("http://127.0.0.1:6002/a.js broke at 12:09:59"), err("fresh"), err("fresh", viewport="mobile"),
             err("http://127.0.0.1:6002/x", "network", status=500)]
    got = {(e["message"][-8:], e.get("status")): e["state"] for e in report.classify(before, after)}
    assert got[("12:09:59", None)] == "unchanged" and got[("fresh", None)] == "new" and got[("old", None)] == "fixed"
    assert got[("1:6002/x", 500)] == "new" and got[("1:5001/x", 404)] == "fixed"
    fresh = next(e for e in report.classify(before, after) if e["message"] == "fresh")
    assert fresh["count"] == 2 and fresh["viewports"] == ["desktop", "mobile"]


def shot(changed, large=False):
    return {"changed": changed, "large": large}


def test_the_summary_says_no_visual_change_plainly():
    assert report.summary({"status": "ok", "errors": [], "targets": [{"shots": [shot(False)]}]}) \
        == "no new errors, no visual change"
    text = report.summary({"status": "ok", "targets": [{"shots": [shot(True, True), shot(False)]}], "errors": [
        {"state": "new", "category": "console"}, {"state": "new", "category": "console"},
        {"state": "new", "category": "network"}, {"state": "unchanged", "category": "server"}]})
    assert text == "2 new console errors, 1 failed request, 1 of 2 screenshots changed, 1 by a lot"


def check(status="ok", new=0, large=0, cid="abc12345"):
    return {"id": cid, "status": status, "new": new, "large": large, "summary": "things"}


def test_qa_approval_needs_a_check_for_a_front_end_change_and_an_explanation_for_findings():
    assert "run browser_check" in report.refusal([], [], required=True)
    assert report.refusal([], [], required=False) == ""
    assert report.refusal([check()], [], required=True) == ""
    for finding in (check(new=1), check(large=1), check("no_base"), check("failed")):
        assert "Browser check abc12345 explained:" in report.refusal([finding], [], required=True)
        said = ["QA done.\nBrowser check abc12345 explained: the new 404 is the removed legacy icon."]
        assert report.refusal([finding], said, required=True) == ""
    # a bare marker, or one for another check, explains nothing
    assert report.refusal([check(new=1)], ["Browser check abc12345 explained: ok"], required=True)
    assert report.refusal([check(new=1)], ["Browser check ffffffff explained: a long enough reason here"], required=True)
    # a later quieter check does not wash away an earlier finding at the same commit
    assert report.refusal([check(new=1), check(cid="b")], [], required=True)
    # no browser on this machine: not held up
    assert report.refusal([check("unavailable")], [], required=True) == ""
    assert report.refusal([check("failed"), check(cid="b")], [], required=True) == ""
