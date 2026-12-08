"""A ticket's pull requests that a person opened, found by the ticket key in their branch or title. Pure."""

from __future__ import annotations

import re

# a ticket here has nothing left to do once its change is merged; anywhere else, a merge is a surprise a person should see
SETTLES = ("pr_open", "pr_in_review", "dispatched")


def verdict(key: str, prs: list[dict], main: str) -> tuple[str, str]:
    """("merged" | "closed" | "", url): what happened to this ticket's pull requests. "merged" is into `main` only: one
    merged into another branch has not shipped. An open one means it is not over."""
    named = re.compile(rf"(?<![A-Za-z0-9]){re.escape(key)}(?![0-9])", re.I)
    mine = [p for p in prs if named.search(p["branch"]) or named.search(p["title"])]
    if not mine or any(p["state"] == "OPEN" for p in mine):
        return "", ""
    shipped = next((p for p in mine if p["merged"] and p["base"] == main), None)
    if shipped:
        return "merged", shipped["url"]
    if any(p["merged"] for p in mine):
        return "", ""
    return "closed", mine[0]["url"]
