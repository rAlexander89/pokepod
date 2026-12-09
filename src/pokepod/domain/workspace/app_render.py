"""Did the app render, and if not, what does it take? Pure.

A port that answers is not an app that works: a server can answer every page with a 500 because it needs a cloud
profile. This reads what a page and the app's output said and names the cause and the one thing the person has to give.
"""

from __future__ import annotations

import re

CAUSES = ("cloud", "login", "port", "build", "crashed", "error")
_RULES = (
    ("cloud", re.compile(r"Cannot access bound resources|sst/node|AWS_PROFILE|Unable to locate credentials|ExpiredToken|"
                         r"CredentialsProviderError|SSO session|The security token included in the request", re.I)),
    ("port", re.compile(r"EADDRINUSE|address already in use|port \d+ is (already )?in use", re.I)),
    ("build", re.compile(r"Failed to compile|Build failed|SyntaxError|Cannot find module|ModuleNotFoundError|error TS\d+|"
                         r"Module not found", re.I)),
)
_ASK = {
    "cloud": "This app needs cloud credentials to run (for example AWS through `sst bind`). Choose a profile and stage for it, "
             "or mark the app 'cannot be tested locally'.",
    "login": "This app asks you to sign in before it shows anything. Give the app a test account (the names of the "
             "environment variables that hold it), or mark it 'cannot be tested locally'.",
    "port": "The port is already in use. Stop whatever holds it, or give the app a command with {port}.",
    "build": "The app failed to build. Run its start command in the repo and fix the build error shown below.",
    "crashed": "The app stopped right after it started. The last lines it printed are below.",
    "error": "The app answered with a server error on its first page. The page and the last lines it printed are below.",
}
NEEDS = {"cloud": "cloud", "login": "login"}  # the cause that is also a thing an app takes to run


def classify(status: int, body: str = "", log: str = "", location: str = "", exited: bool = False) -> dict:
    """{ok, cause, needs, ask}: `ok` when the home page came back as a page. A 2xx or 3xx (not to a sign-in) is ok."""
    text = f"{body}\n{log}"
    if exited:
        cause = next((c for c, rule in _RULES if rule.search(text)), "crashed")
    elif status in (401, 403) or (300 <= status < 400 and re.search(r"login|signin|sign-in|auth", location, re.I)):
        cause = "login"
    elif status >= 500 or status == 0:
        cause = next((c for c, rule in _RULES if rule.search(text)), "error")
    else:
        return {"ok": True, "cause": "", "needs": "", "ask": ""}
    return {"ok": False, "cause": cause, "needs": NEEDS.get(cause, ""), "ask": _ASK[cause]}
