"""Taking a credential out of text. Pure, shared by the fix memory and the environment scout, so a secret is never written
down by either.

Anything that looks like a key, a token, a password or a credential is replaced; a name that looks like a secret has its value
hidden. A caller may add its own patterns. A pattern that is not a valid expression is skipped, not fatal.
"""

from __future__ import annotations

import re
from typing import Iterable

SECRET_KEY = re.compile(r"(token|secret|passw|credential|api[_-]?key|private[_-]?key|auth|cookie|session[_-]?id|signature)", re.I)
_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----[\s\S]{0,20000}?(?:-----END [A-Z ]{0,30}PRIVATE KEY-----|$)"),
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\b[spr]k_(?:live|test)_[A-Za-z0-9]{10,}"),  # Stripe
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),  # Google API keys
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}"),  # npm tokens
    re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"(?i)\b(basic)\s+[A-Za-z0-9+/=]{16,}"),
)
_CREDENTIALED_URL = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@")
_ASSIGNED = re.compile(r"(?i)\b([A-Za-z0-9_.-]*(?:token|secret|passw(?:or)?d|credential|api[_-]?key|auth|cookie)[A-Za-z0-9_.-]*)"
                       r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;&\"']+)")
_LONG = re.compile(r"\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}\b")
_HEX = re.compile(r"\b[0-9a-f]{32,}\b", re.I)
REDACTED = "[redacted]"


def redact(text: str, extra: Iterable[str] = ()) -> str:
    """The text with what looks like a key, token, password or credential taken out, and anything matching a pattern the
    person added. A pattern that is not a valid expression is skipped, not fatal."""
    text = str(text or "")
    for pattern in _PATTERNS:
        text = pattern.sub(REDACTED, text)
    text = _CREDENTIALED_URL.sub(lambda m: m.group(1) + REDACTED + "@", text)
    text = _ASSIGNED.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    text = _HEX.sub(REDACTED, text)
    text = _LONG.sub(REDACTED, text)
    for raw in extra:
        try:
            text = re.sub(raw, REDACTED, text)
        except re.error:
            continue
    return text
