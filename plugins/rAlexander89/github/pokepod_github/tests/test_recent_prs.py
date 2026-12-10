import json
import subprocess

from pokepod_github.forge import GitHub

PR = {"html_url": "u", "state": "closed", "merged_at": "2026-12-08T00:00:00Z", "head": {"ref": "b"}, "base": {"ref": "main"},
      "title": "t"}


def test_the_second_ask_sends_the_tag_and_keeps_the_answer_when_unchanged():
    asked = []

    def run(argv, cwd):
        asked.append(argv)
        if len(asked) == 1:
            return subprocess.CompletedProcess(argv, 0, f'HTTP/2.0 200 OK\r\nEtag: W/"abc"\r\n\r\n{json.dumps([PR])}', "")
        return subprocess.CompletedProcess(argv, 1, "HTTP/2.0 304 Not Modified\r\n\r\n", "gh: HTTP 304")

    forge = GitHub(runner=run)
    first = forge.recent_prs("o/r")
    assert first == [{"url": "u", "state": "CLOSED", "merged": True, "branch": "b", "base": "main", "title": "t"}]
    assert forge.recent_prs("o/r") == first and asked[1][-1] == 'If-None-Match: W/"abc"'
