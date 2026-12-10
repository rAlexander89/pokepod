"""GitHub through the `gh` CLI and the login already on this machine. Reading, and one write: posting a review."""

from __future__ import annotations

import json
import subprocess
from typing import Callable

Runner = Callable[[list[str], "str | None"], "subprocess.CompletedProcess[str]"]
FIELDS = "number,title,body,url,author,isDraft,headRefOid,reviews"


def _run(argv: list[str], stdin: str | None) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(argv, input=stdin, capture_output=True, text=True, check=False, timeout=60)


class GitHub:
    def __init__(self, runner: Runner = _run):
        self._runner = runner

    def _gh(self, *args: str, stdin: str | None = None) -> str:
        proc = self._runner(["gh", *args], stdin)
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or "gh failed").strip()[-300:])
        return proc.stdout

    def me(self) -> str:
        return self._gh("api", "user", "--jq", ".login").strip()

    def open_pulls(self, repo: str) -> list[dict]:
        return json.loads(self._gh("pr", "list", "--repo", repo, "--state", "open", "--limit", "100", "--json", FIELDS))

    def asked_of_me(self, repo: str) -> set[int]:
        """Includes requests made to a team I am in."""
        out = self._gh("pr", "list", "--repo", repo, "--state", "open", "--limit", "100",
                       "--search", "review-requested:@me", "--json", "number")
        return {p["number"] for p in json.loads(out)}

    def diff(self, repo: str, number: int) -> str:
        return self._gh("pr", "diff", str(number), "--repo", repo)

    def state(self, repo: str, number: int) -> dict:
        return json.loads(self._gh("pr", "view", str(number), "--repo", repo, "--json", "state,headRefOid"))

    def post_review(self, repo: str, number: int, request: dict) -> str:
        out = self._gh("api", f"repos/{repo}/pulls/{number}/reviews", "-X", "POST", "--input", "-",
                       stdin=json.dumps(request))
        return json.loads(out or "{}").get("html_url", "")
