"""The list of Pokepod releases, from GitHub's public API.

One unauthenticated GET. It sends no token, no cookie and nothing about the person or the machine: the request is the
address and a generic client name. GitHub sees the usual things any request shows (the address it came from). A failure is
turned into a sentence that says what to do about it, because the person reading it is usually offline or rate limited.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Callable

from pokepod.application.ports.updates import SourceUnavailable

REPOSITORY = "rAlexander89/pokepod"
URL = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=30"
CLIENT = "pokepod-update-check"  # a name for the check, not for the person, the install or the version


def _real_open(request, timeout):
    """The one place a request leaves the machine. Tests replace it, so none can reach GitHub by accident."""
    return urllib.request.urlopen(request, timeout=timeout)


class GithubReleases:
    def __init__(self, urlopen: Callable | None = None, timeout: float = 10.0, url: str = URL):
        self._open, self._timeout, self._url = urlopen or _real_open, timeout, url

    def fetch(self) -> list[dict]:
        request = urllib.request.Request(self._url, headers={"Accept": "application/vnd.github+json", "User-Agent": CLIENT,
                                                             "X-GitHub-Api-Version": "2022-11-28"})
        try:
            with self._open(request, timeout=self._timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                raise SourceUnavailable("GitHub is limiting requests from this address for a while. Try again in a few minutes.") from e
            if e.code == 404:
                raise SourceUnavailable(f"GitHub does not show a repository {REPOSITORY} (or it has no releases page).") from e
            raise SourceUnavailable(f"GitHub answered {e.code} when asked for the releases. Try again later.") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            why = getattr(e, "reason", e)
            raise SourceUnavailable(f"Could not reach github.com ({why}). Check the connection; nothing was changed.") from e
        try:
            rows = json.loads(raw)
        except ValueError as e:
            raise SourceUnavailable("GitHub answered with something that is not a list of releases.") from e
        if not isinstance(rows, list):
            raise SourceUnavailable("GitHub answered with something that is not a list of releases.")
        return rows
