"""Recognise a run that failed because the Atlassian connector is not connected in Claude Code.

The signals below are text the run leaves behind: its answer, and the saved stream of its output. They are a
heuristic, not a documented contract of the Claude CLI, and they have not been checked against a real run with the
connector missing (see README).
"""

from __future__ import annotations

from pathlib import Path

from pokepod import plugin_api as api

CONNECTOR_MESSAGE = "The Atlassian connector is not connected in Claude Code. Connect it there and try again."

_SIGNALS = (
    "no such tool",
    "not connected",
    "not available",
    "unavailable",
    "not installed",
    "not authenticated",
    "needs authentication",
    "don't have access",
    "do not have access",
    "doesn't have access",
    "does not have access",
)
_SAVED_OUTPUT_TAIL = 400_000  # characters of the saved run output that are searched


def connector_missing(result: api.AgentRunResult) -> bool:
    """True when the run's text names Atlassian and says its tools were not there."""
    texts = [result.output or ""]
    if result.output_path:
        try:
            texts.append(Path(result.output_path).read_text(errors="replace")[-_SAVED_OUTPUT_TAIL:])
        except OSError:
            pass  # no saved output: the answer alone is what there is
    blob = "\n".join(texts).lower()
    return "atlassian" in blob and any(signal in blob for signal in _SIGNALS)
