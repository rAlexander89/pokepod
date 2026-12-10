"""QA's own start tries the app's other commands when the saved one answers with an error page, and says which worked."""
import sys
import textwrap

import pytest

from pokepod.adapters.runner import toolbox
from pokepod.domain.execution.app_failure import AppStartFailure
from pokepod.domain.workspace import app_alternatives as alt

SERVER = textwrap.dedent("""
    import http.server, sys
    status = int(sys.argv[2])
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<html><body><h1>ok</h1></body></html>" if status == 200 else b"Cannot access bound resources: sst/node"
            self.send_response(status); self.send_header("Content-Type", "text/html"); self.end_headers(); self.wfile.write(body)
        def log_message(self, *a): pass
    http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
""")


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "serve.py").write_text(SERVER)
    return tmp_path


def command(status):
    return f"{sys.executable} serve.py {{port}} {status}"


def session(repo, saved, others, **more):
    asked = []

    def alternatives():
        asked.append(1)
        return others

    s = toolbox.LocalAppSession(toolbox.AppSettings(role="qa", worktree=repo, app_cmd=saved, alternatives=alternatives, **more))
    s.asked = asked
    return s


def test_the_other_command_that_renders_is_used_and_the_answer_says_so(repo):
    s = session(repo, command(500), [command(200)])
    try:
        got = s.start_app()
        assert got["url"].startswith("http://127.0.0.1:") and got["command"] == command(200)
        assert "returned HTTP 500" in got["note"] and "rendered, so this run used it" in got["note"]
        assert "The saved command is unchanged" in got["note"]
        assert s.switched["saved"] == command(500) and s.switched["used"] == command(200)
        assert [t["command"] for t in s.switched["tried"]] == [command(500)]
    finally:
        s.stop_app()


def test_nothing_is_tried_while_the_saved_command_renders(repo):
    s = session(repo, command(200), [command(500)])
    try:
        got = s.start_app()
        assert "note" not in got and s.switched is None and s.asked == []
    finally:
        s.stop_app()


def test_when_none_renders_the_failure_lists_every_way_that_was_tried(repo):
    s = session(repo, command(500), [command(503), command(502)])
    with pytest.raises(AppStartFailure) as e:
        s.start_app()
    text = str(e.value)
    assert "came back as HTTP 500" in text and "Other ways to start this app were tried" in text
    assert "Every way was tried and none rendered" in text and s.switched is None and s._use is None


def test_no_alternatives_gives_the_plain_failure_as_before(repo):
    s = session(repo, command(500), [])
    with pytest.raises(AppStartFailure) as e:
        s.start_app()
    assert "Other ways" not in str(e.value)


def test_an_alternative_that_does_not_start_is_skipped_and_the_next_is_tried(repo):
    s = session(repo, command(500), ["pokepod-no-such-program {port}", command(200)])
    try:
        got = s.start_app()
        assert got["command"] == command(200)
        assert [t["command"] for t in s.switched["tried"]][0] == command(500) and len(s.switched["tried"]) == 2
    finally:
        s.stop_app()


def test_a_failing_lookup_of_alternatives_never_hides_the_failure(repo):
    def broken():
        raise RuntimeError("nope")

    s = toolbox.LocalAppSession(toolbox.AppSettings(role="qa", worktree=repo, app_cmd=command(500), alternatives=broken))
    with pytest.raises(AppStartFailure) as e:
        s.start_app()
    assert "came back as HTTP 500" in str(e.value)


# --- the words ------------------------------------------------------------------------------------------------------

def test_the_summary_names_each_failure_and_the_one_that_worked():
    tried = [{"command": "pnpm run start", "short": "start", "said": alt.said({"status": 500, "cause": "cloud"})}]
    text = alt.summary(tried, "pnpm run dev")
    assert text.startswith("`start` returned HTTP 500 (needs cloud bindings); `dev` rendered")
    assert alt.summary(tried).endswith("none rendered.")


def test_the_alternatives_are_each_once_in_order_and_at_most_four():
    assert alt.others(["a", "b", "a", "c", "", "d", "e", "f"], "c") == ["a", "b", "d", "e"]
    assert alt.short("PORT={port} bin/dev") == "bin/dev" and alt.short("python3 -m uvicorn app:app") == "uvicorn"
