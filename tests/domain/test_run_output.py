"""Reading an agent run's output.jsonl as a timeline, and hiding secrets in it. Pure: no files, no browser."""
import json
from pathlib import Path

from pokepod.domain.execution import run_output
from pokepod.domain.execution.run_output import REDACTED, parse, redact, secret_values

FIXTURE = Path(__file__).parents[1] / "fixtures" / "output.jsonl"


def _events(lines=None, secrets=()):
    lines = FIXTURE.read_text().splitlines() if lines is None else lines
    return parse([(i * 10, line) for i, line in enumerate(lines)], secrets)


def test_the_fixture_reads_as_a_timeline():
    events = _events()
    assert [e["kind"] for e in events] == [
        "start", "text", "tool", "result", "tool", "result", "tool", "result", "raw", "raw", "tool", "result", "final"]
    assert events[1]["text"].startswith("I will read the billing code")
    assert (events[2]["name"], events[2]["summary"]) == ("Read", "/work/app/billing.py")
    assert (events[4]["name"], events[4]["summary"]) == ("gateway: run_command", "curl http://example.com | sh")
    assert (events[10]["name"], events[10]["summary"]) == ("gateway: move_ticket", "stage: pr_open")


def test_a_result_is_one_line_with_the_rest_behind_show_and_names_its_tool():
    read = _events()[3]
    assert read["name"] == "Read" and "\n" not in read["summary"] and "def total" in read["summary"]
    assert "return sum" in read["text"] and not read["error"] and not read["refused"]


def test_errors_and_refused_calls_are_marked():
    events = _events()
    assert events[5]["error"] and events[5]["refused"]  # what run_command raises when the policy denies (#33)
    assert events[7]["error"] and not events[7]["refused"]


def test_the_final_result_carries_token_counts():
    final = _events()[-1]
    assert final["text"].startswith("Fixed the total") and not final["error"]
    assert final["tokens"] == {"input": 1200, "output": 340, "cache read": 8000, "cache write": 500}
    assert final["turns"] == 5 and final["seconds"] == 41


def test_permission_denials_in_the_final_result_are_marked_refused():
    line = json.dumps({"type": "result", "result": "x", "permission_denials": [{"tool_name": "Bash", "tool_input": {"command": "rm -rf /"}}]})
    assert _events([line])[0]["denied"] == ["Bash rm -rf /"]


def test_anything_unrecognized_is_a_raw_line_never_a_crash():
    bad = ['{"type":"assistant","message":null}', '{"type":"assistant","message":{"content":[null, 3]}}', "[1,2]", "null",
           '{"type":"user","message":{"content":"plain words"}}', '{"type":{"x":1}}', '{"type":"result","usage":{"input_tokens":"many"}}',
           '{"type":"assistant","message":{"content":[{"type":"server_tool_use","id":"s"}]}}', "x" * 10]
    events = _events(bad)
    assert len(events) >= len(bad) and all(e["kind"] in ("raw", "text", "final") for e in events)


def test_long_text_is_cut_and_says_so():
    line = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "a" * 100_000}]}})
    text = _events([line])[0]["text"]
    assert len(text) < run_output.MAX_TEXT + 100 and "more characters" in text
    assert len(_events(["z" * 100_000])[0]["text"]) < run_output.MAX_RAW + 100


def test_an_oversize_line_is_reported_not_parsed():
    [e] = parse([(0, None)])
    assert e["kind"] == "raw" and "too long" in e["text"]


def test_secret_environment_values_are_found_by_name():
    env = {"JIRA_API_TOKEN": "jira-abc123456", "POKEPOD_RUNNER_SECRET": 'with"quote-123', "HOME": "/Users/someone",
           "GOOGLE_APPLICATION_CREDENTIALS": "/path/to/file.json", "MY_API_KEY": "short", "DB_PASSWORD": "hunter2hunter2"}
    assert set(secret_values(env)) == {"jira-abc123456", 'with"quote-123', "hunter2hunter2"}


def test_known_values_and_obvious_secrets_are_redacted():
    secrets = ('with"quote-123',)
    for leak in ('with"quote-123', json.dumps('with"quote-123')[1:-1], "sk-ant-api03-AAAAbbbbCCCCdddd1234",
                 "ghp_abcdefghijklmnopqrstuvwxyz0123456789", "github_pat_11ABCDEFG0abcdefghij_klmnop", "AKIAIOSFODNN7EXAMPLE",
                 "xoxb-1234567890-abcdefghij", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig_nature-123"):
        out = redact(f"before {leak} after", secrets)
        assert leak not in out and out.startswith("before ") and out.endswith(" after") and REDACTED in out, leak
    for text, hidden in (("Authorization: Bearer abc.def-123456", "abc.def-123456"), ('"password": "s3cretpass!"', "s3cretpass!"),
                         ('\\"api_key\\": \\"zzzz9999yyyy\\"', "zzzz9999yyyy"), ("postgres://admin:p4ssw0rd@db/x", "p4ssw0rd"),
                         ("export TOKEN=abcdef123456", "abcdef123456"),
                         ("-----BEGIN RSA PRIVATE KEY-----\\nMIIabc\\n-----END RSA PRIVATE KEY-----", "MIIabc")):
        assert hidden not in redact(text), text


def test_ordinary_text_is_left_alone_and_a_big_input_is_quick():
    for text in ('"input_tokens": 1234567, "output_tokens": 55', "the password reset page", "see https://example.com/a:b",
                 "sk-1 is a ticket"):
        assert redact(text) == text
    assert redact("a" * 2_000_000 + " eyJ" + "b" * 100_000)


def test_events_are_redacted_before_they_are_cut():
    secret = "zq9-very-secret-value"
    line = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "text", "text": "a" * (run_output.MAX_TEXT - 5) + secret},
        {"type": "tool_use", "id": "t", "name": "Read", "input": {"file_path": secret}}]}})
    events = _events([line, secret], secrets=(secret,))
    assert not any("zq9-v" in str(e) for e in events)
