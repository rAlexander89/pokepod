"""What a plugin declares about itself, and what each tool it provides declares as data."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping


@dataclass(frozen=True)
class ToolSpec:
    """A tool a plugin provides. Retry, timeout, and idempotency are data, so the engine can act on them without
    running the tool's code."""
    name: str                       # "item.comment", or "github.request_review" for a plugin's own tool
    operation: str                  # the contract operation it implements, e.g. "item.comment"
    timeout_seconds: float = 30.0
    retries: int = 0
    idempotent: bool = False
    writes_external: bool = False   # True when the call changes something outside pokepod
    description: str = ""


@dataclass(frozen=True)
class Manifest:
    name: str                       # the identity: "author/name", e.g. "rAlexander89/github"
    source: str                     # the repository the plugin is published from: an https URL, required to load
    version: str                    # the plugin's own semver
    api: str                        # a version range of the plugin API, e.g. ">=0.1,<0.2"
    provides: tuple[str, ...] = ()  # ports it implements, e.g. ("ItemSource", "ToolLifecycle")
    settings_version: int = 1
    tools: tuple[ToolSpec, ...] = ()
