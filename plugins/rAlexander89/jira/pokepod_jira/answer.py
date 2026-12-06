"""Read a run's answer. The answer is untrusted text: it is parsed, checked against SYNC_SCHEMA, and only then used.

Each failure raises ContractError with a message the user can act on. `retryable` is False for a refusal and for a
missing connector (the same call will fail again until the user acts), and True for a malformed answer or a run
that did not finish (a fresh run may succeed).
"""

from __future__ import annotations

import json
import re
from typing import Any

from pokepod import plugin_api as api

from .connector import CONNECTOR_MESSAGE, connector_missing
from .schema import SYNC_SCHEMA, problems

_REFUSAL_LIMIT = 300  # characters of a refusal's reason shown to the user


def parse_json(text: str) -> Any:
    """The JSON value in a model's reply. Accepts a fenced block, or JSON with a line of prose around it."""
    text = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise
        return json.loads(text[start:end + 1])


def read_answer(result: api.AgentRunResult) -> dict:
    """The sync payload in a run's answer. Raises ContractError for a failed run, a missing connector, a refusal,
    or an answer that does not match SYNC_SCHEMA."""
    if result.status != "completed":
        if connector_missing(result):
            raise api.ContractError(CONNECTOR_MESSAGE, retryable=False)
        raise api.ContractError(
            f"the Jira read did not finish: the agent run {result.status} (exit code {result.exit_code})",
            retryable=True)
    try:
        data = parse_json(result.output)
    except ValueError as e:
        if connector_missing(result):
            raise api.ContractError(CONNECTOR_MESSAGE, retryable=False) from e
        raise api.ContractError("Claude Code's answer for the Jira read was not JSON; the read can be retried",
                                retryable=True) from e

    if isinstance(data, dict) and set(data) == {"refused"} and isinstance(data["refused"], str):
        if connector_missing(result):
            raise api.ContractError(CONNECTOR_MESSAGE, retryable=False)
        reason = data["refused"][:_REFUSAL_LIMIT]
        raise api.ContractError(f"Jira refused the read: {reason}", retryable=False)

    found = problems(data, SYNC_SCHEMA)
    if found:
        raise api.ContractError(
            "Claude Code's answer for the Jira read does not match the expected shape: " + "; ".join(found[:5]),
            retryable=True)
    return data
