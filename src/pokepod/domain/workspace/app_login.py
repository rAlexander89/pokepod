"""How QA signs in to an app, as a person records it. Pure.

An app's sign-in can be a form (the default: Pokepod reads the page's own form), a JSON endpoint (a single-page app that posts
`{email, password}` to `/api/auth/login`), or a session the person made once in a real browser (SSO, MFA, anything Pokepod
must never type into). Whichever it is, the account itself is kept by the NAMES of environment variables, or in a browser session
file on this machine; no password, code or token is ever stored here, shown, or put in a note.
"""

from __future__ import annotations

import re

FORM, JSON, SESSION = "form", "json", "session"
HOWS = (FORM, JSON, SESSION)
LABELS = {FORM: "the app's own sign-in form", JSON: "a JSON sign-in endpoint", SESSION: "a saved browser session (SSO, MFA)"}
_FIELD = re.compile(r"[A-Za-z_][\w.\-\[\]]{0,59}")
_PATH = re.compile(r"/[\w\-./~%]{0,200}")


def clean(raw) -> dict:
    """The sign-in setting as saved: {} when nothing is set, else {how, path, user_field, password_field}. What cannot be
    right is refused with what to send instead."""
    if not isinstance(raw, dict) or not str(raw.get("how", "")).strip():
        return {}
    how = str(raw["how"]).strip().lower()
    if how not in HOWS:
        raise ValueError(f"sign in is one of {', '.join(HOWS)}")
    out = {"how": how, "path": "", "user_field": "", "password_field": ""}
    if how == JSON:
        path = str(raw.get("path", "")).strip()
        if not _PATH.fullmatch(path) or ".." in path.split("/"):
            raise ValueError("the JSON sign-in endpoint is a path on the app itself, such as /api/auth/login (never another site)")
        out["path"] = path
        for key, default in (("user_field", "email"), ("password_field", "password")):
            value = str(raw.get(key, "")).strip() or default
            if not _FIELD.fullmatch(value):
                raise ValueError(f"{key.replace('_', ' ')} is the NAME of a field in the request, such as {default}")
            out[key] = value
    return out


def words(login: dict, name: str, has_account: bool) -> str:
    """One sentence for an agent or a person: how QA signs in to this app. Names and commands, never a value."""
    how = (login or {}).get("how", "")
    if how == SESSION:
        return (f"QA signs in with the browser session you saved: run `pokepod app signin {name}` once, sign in in the window "
                "(SSO and MFA included), and QA reuses it. Pokepod never types your password or a code.")
    if how == JSON:
        return (f"QA signs in by posting JSON to {login['path']} (fields {login['user_field']} and {login['password_field']}) "
                "with the test account named in the settings.")
    if has_account:
        return "QA signs in with the test account named in the settings, through the app's own form."
    return ""
