"""A board link is fine by either route, and a failure says what to do about it (issue 65)."""
import subprocess

import pytest

from pokepod.adapters.tracker.integrations import Check, atlassian_connection, check_board_link
from pokepod.domain.workspace.config import BoardLink

LINK = BoardLink("jira", "35", "Team board")


class Reader:
    def __init__(self, token: bool, answer: Check = Check(True, "Team board")):
        self.token, self.answer = token, answer

    def configured(self):
        return self.token

    def check_board(self, link):
        return self.answer


def check(reader, state):
    return check_board_link(LINK, reader, lambda: state)


def test_either_route_is_enough_and_is_named():
    assert check(Reader(False), "connected") == Check(True, "Team board, via the Atlassian connection")
    assert check(Reader(True), "missing") == Check(True, "Team board, via the API token")
    assert check(Reader(True), "connected").detail.endswith("via the API token")
    assert check(Reader(True, Check(False, "HTTP 401 from x")), "connected").ok


def test_a_failure_says_what_is_wrong():
    neither = check(Reader(False), "missing")
    assert not neither.ok and "pokepod init" in neither.detail and "JIRA_API_TOKEN" in neither.detail
    wrong = check(Reader(True, Check(False, "HTTP 401 from x")), "missing")
    assert wrong.detail.startswith("Jira rejected the credentials") and "must be set" not in wrong.detail
    assert "sign in again" in check(Reader(False), "sign_in").detail
    assert "no board 35" in check(Reader(True, Check(False, "HTTP 404 from x")), "missing").detail


@pytest.mark.parametrize("listed, state", [
    ("atlassian: https://mcp.atlassian.com/v1/mcp (HTTP) - \u2714 Connected\n", "connected"),
    ("atlassian: https://x - ! Needs authentication\n", "sign_in"),
    ("atlassian: https://x - \u2718 Failed to connect\n", "failing"),
    ("other: x - Connected\n", "missing"),
])
def test_the_connection_is_read_from_claude_s_own_list(listed, state):
    run = lambda *a, **k: subprocess.CompletedProcess(a, 0, listed, "")
    assert atlassian_connection("claude", run) == state
