"""Finding an app's sign-in form from its page, so QA can sign in to apps that do not look like the one Pokepod was first built
for. Pure.

Apps differ in where the form is (`/login`, `/signin`, `/auth/login`, wherever a signed-out visit redirects), what its fields
are called (`email`, `username`, `user[email]`), and what else it needs sent back (a CSRF token in a hidden input). The page
says all of it. `find` reads the first form that has a password field: its action, its method, every hidden field with the value
the page gave, the name of the field before the password (the user name) and the password field's name. `succeeded` judges the
reply: a redirect that is not back to a sign-in page, or a page that no longer asks for a password. Only names and paths are
returned for display; the values of hidden fields are held for one request and never shown.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

COMMON_PATHS = ("/login", "/signin", "/sign-in", "/auth/login", "/users/sign_in", "/account/login", "/session/new")
_USER_TYPES = {"email", "text", "tel", ""}
_USER_NAMES = ("email", "user", "login", "mail", "account")


@dataclass
class Form:
    action: str  # an absolute URL
    method: str
    hidden: dict = field(default_factory=dict)  # name -> value the page gave (held for one request, never shown)
    user: str = ""  # the name of the field that takes the user name
    password: str = ""  # the name of the field that takes the password

    def names(self) -> dict:
        """What can be shown: the paths and field names, no values."""
        return {"action": urlsplit(self.action).path or "/", "user": self.user, "password": self.password,
                "hidden": sorted(self.hidden)}

    def data(self, user: str, password: str) -> dict:
        return {**self.hidden, self.user: user, self.password: password}


class _Forms(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms: list[dict] = []
        self._open: dict | None = None

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "form":
            self._open = {"action": a.get("action", ""), "method": a.get("method", "get").lower(), "inputs": []}
            self.forms.append(self._open)
        elif tag == "input" and self._open is not None and a.get("name"):
            self._open["inputs"].append({"name": a["name"], "type": a.get("type", "text").lower(), "value": a.get("value", ""),
                                         "autocomplete": a.get("autocomplete", "").lower(), "disabled": "disabled" in a})

    def handle_endtag(self, tag):
        if tag == "form":
            self._open = None


def has_password_field(html: str) -> bool:
    return any(i["type"] == "password" for f in _parse(html) for i in f["inputs"])


def _parse(html: str) -> list[dict]:
    parser = _Forms()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:  # broken markup is the page's problem: whatever was read so far is used
        pass
    return parser.forms


def find(html: str, page_url: str) -> Form | None:
    """The first form on the page that has a password field, or None."""
    for f in _parse(html):
        inputs = [i for i in f["inputs"] if not i["disabled"]]
        password = next((i for i in inputs if i["type"] == "password"), None)
        if password is None:
            continue
        before = inputs[: inputs.index(password)]
        candidates = [i for i in before if i["type"] in _USER_TYPES]
        user = next((i for i in candidates if i["autocomplete"] in ("username", "email")), None) or next(
            (i for i in candidates if any(w in i["name"].lower() for w in _USER_NAMES)), None) or (
            candidates[-1] if candidates else None)
        if user is None:
            continue
        hidden = {i["name"]: i["value"] for i in inputs if i["type"] == "hidden"}
        action = urljoin(page_url, f["action"]) if f["action"] else page_url
        return Form(action=action, method="post" if f["method"] != "get" else "get", hidden=hidden, user=user["name"],
                    password=password["name"])
    return None


def looks_like_login(path: str) -> bool:
    path = (path or "").lower().split("?")[0]
    return any(w in path for w in ("login", "signin", "sign-in", "sign_in", "session/new", "/auth"))


def succeeded(status: int, location: str, body: str, signed_cookie: bool) -> bool:
    """Did the sign-in work? A redirect somewhere other than a sign-in page, or a page that no longer asks for a password.
    A bare 200 with the form again is a refusal, however polite the status."""
    if status >= 400:
        return False
    if 300 <= status < 400:
        return bool(location) and not looks_like_login(urlsplit(location).path)
    return not has_password_field(body) and signed_cookie
