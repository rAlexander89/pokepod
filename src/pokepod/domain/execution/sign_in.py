"""Signing in to an app when it is not an HTML form: a JSON endpoint, a second factor, another site's sign-in. Pure.

`find_json` reads an app's own page and scripts for the call its sign-in makes (`fetch('/api/auth/login', {method: 'POST',
body: JSON.stringify({email, password})})`) and returns where it goes and what the fields are called, never a value.
`judge` reads the reply: signed in, refused, asked for a second factor, sent to another site (SSO), or answered with a token and
no session cookie (which QA cannot carry). Pokepod never types a password it was not given or a code at all: the second factor
and the other site are the person's, handled by a saved browser session (see `session_store`).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

COMMON_PATHS = ("/api/auth/login", "/api/login", "/api/auth/signin", "/api/session", "/api/sessions", "/api/v1/auth/login",
                "/auth/login", "/api/users/sign_in")
SIGNED_IN, REFUSED, MFA, SSO, TOKEN_ONLY = "signed_in", "refused", "mfa", "sso", "token_only"
_URLISH = re.compile(r"login|signin|sign-in|sign_in|session|authenticate|auth/token", re.I)
_USER = ("email", "user", "login", "mail", "account", "identifier")
_PASS = ("pass", "pwd", "secret")
_CALL = re.compile(r"""(?:fetch|axios(?:\.post)?|\$\.post|http\.post|\.post)\s*\(\s*(['"`])([^'"`]+)\1""")
_STRINGIFY = re.compile(r"JSON\.stringify\(\s*\{([^{}]*)\}", re.S)
_OBJECT_ARG = re.compile(r"""\(\s*['"`][^'"`]+['"`]\s*,\s*\{([^{}]*)\}""", re.S)
_KEY = re.compile(r"""^\s*(?:['"]([\w.\-\[\]]+)['"]|([A-Za-z_$][\w$]*))\s*(?::|$)""")
_MFA = re.compile(r"(?<![A-Za-z])(mfa|2fa|otp|totp|two[-_ ]factor|second[-_ ]factor|verification[-_ ]code|authenticator|"
                  r"one[-_ ]time[-_ ](?:code|password)|security[-_ ]code|challenge)(?![A-Za-z])", re.I)
_TOKEN_KEYS = ("token", "access_token", "accessToken", "jwt", "id_token", "idToken")


@dataclass(frozen=True)
class JsonLogin:
    url: str  # absolute
    user: str
    password: str

    def names(self) -> dict:
        return {"path": urlsplit(self.url).path or "/", "user": self.user, "password": self.password}

    def body(self, user: str, password: str) -> dict:
        return {self.user: user, self.password: password}


def _keys(body: str) -> list[str]:
    out = []
    for part in body.split(","):
        m = _KEY.match(part)
        if m:
            out.append(m.group(1) or m.group(2))
    return out


def _pick(keys: list[str], words: tuple) -> str:
    return next((k for k in keys if any(w in k.lower() for w in words)), "")


def find_json(texts: list[str], page_url: str) -> JsonLogin | None:
    """The sign-in call in these page or script texts: a POST to a login-looking address with JSON holding a user field and a
    password field. None when no call in them looks like that."""
    for text in texts:
        for m in _CALL.finditer(text or ""):
            if not _URLISH.search(m.group(2)):
                continue
            window = text[m.start(): m.start() + 600]
            body = _STRINGIFY.search(window) or _OBJECT_ARG.search(window)
            if not body:
                continue
            keys = _keys(body.group(1))
            user, password = _pick(keys, _USER), _pick(keys, _PASS)
            if user and password:
                return JsonLogin(urljoin(page_url, m.group(2)), user, password)
    return None


def judge(status: int, location: str, body: str, cookie_set: bool, base_host: str) -> str:
    """What a sign-in reply means. SIGNED_IN only when a session cookie was set and the app did not ask for more."""
    if location:
        host = urlsplit(urljoin(f"http://{base_host}/", location)).hostname or ""
        if host and host != base_host and not _same_loopback(host, base_host):
            return SSO
    text = (body or "")[:20000]
    if status in (401, 403, 200, 202) and _MFA.search(text) and not cookie_set:
        return MFA
    if status >= 400:
        return REFUSED
    if cookie_set:
        return SIGNED_IN
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict) and any(k in data or k in (data.get("data") or {}) for k in _TOKEN_KEYS):
        return TOKEN_ONLY
    return REFUSED


def _same_loopback(a: str, b: str) -> bool:
    return {a, b} <= {"localhost", "127.0.0.1", "::1"}


def is_sso_redirect(location: str, base_host: str) -> bool:
    host = urlsplit(location or "").hostname or ""
    return bool(host) and host != base_host and not _same_loopback(host, base_host)
