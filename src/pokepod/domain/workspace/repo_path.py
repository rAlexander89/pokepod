"""A repo's folder and where it pushes, as a person types them, turned into one form.

No shell sits between Pokepod and git, so `~` and `$HOME` mean nothing to git: they are expanded here, once, when a repo
link is made or read, and nothing downstream has to remember to."""

from __future__ import annotations

import os.path
import re

_HOME_VAR = re.compile(r"^\$(?:HOME|\{HOME\})(?=/|$)")
_URL = re.compile(r"^[a-z+]+://(?:[^/@]*@)?(?P<host>[^/:]+)(?::\d+)?/(?P<path>.+)$", re.I)
_SCP = re.compile(r"^[^/@\s]+@(?P<host>[^/:\s]+):(?P<path>.+)$")


def expanded(path: str) -> str:
    """`~/code/api` and `$HOME/code/api` as the folder they name. Anything else is left as it is."""
    return os.path.expanduser(_HOME_VAR.sub("~", path.strip()))


def absolute(path: str) -> str:
    return os.path.abspath(expanded(path)) if path.strip() else ""


def remote_parts(text: str) -> tuple[str, str]:
    """(host, org/repo) from an address pasted into "Where it pushes": a web page, an https or ssh remote, or `org/repo`
    itself (then the host is ""). Text that is none of these comes back unchanged."""
    text = text.strip()
    m = _URL.match(text) or _SCP.match(text)
    if m is None:
        return "", text
    path = m["path"].split("?")[0].split("#")[0].split("/-/")[0].strip("/")
    if m["host"].lower() == "github.com":
        path = "/".join(path.split("/")[:2])  # a pull request or file page: only the first two parts name the repo
    return m["host"].lower(), path.removesuffix(".git")
