"""The one request that leaves the machine for an update check: what it sends and what each failure says."""
import io
import json
import urllib.error

import pytest

from pokepod.adapters.forge.github_releases import CLIENT, URL, GithubReleases
from pokepod.application.ports.updates import SourceUnavailable


class Reply:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def asking(answer):
    seen = {}

    def urlopen(request, timeout):
        seen["request"], seen["timeout"] = request, timeout
        if isinstance(answer, Exception):
            raise answer
        return Reply(answer)
    return urlopen, seen


def test_it_asks_the_public_list_with_no_credentials_and_a_generic_client_name():
    urlopen, seen = asking(json.dumps([{"tag_name": "v0.1.0a1"}]).encode())
    assert GithubReleases(urlopen).fetch() == [{"tag_name": "v0.1.0a1"}]
    request = seen["request"]
    assert request.full_url == URL and request.get_method() == "GET" and request.data is None
    headers = {k.lower(): v for k, v in request.header_items()}
    assert headers["user-agent"] == CLIENT == "pokepod-update-check"
    assert not {"authorization", "cookie", "x-pokepod-instance"} & set(headers)
    assert seen["timeout"] == 10.0


@pytest.mark.parametrize("code, words", [(403, "limiting requests"), (429, "limiting requests"), (404, "does not show a repository"), (500, "answered 500")])
def test_an_http_failure_says_what_it_was_in_words(code, words):
    err = urllib.error.HTTPError(URL, code, "x", {}, io.BytesIO(b""))
    with pytest.raises(SourceUnavailable, match=words):
        GithubReleases(asking(err)[0]).fetch()


def test_offline_says_so_and_that_nothing_changed():
    with pytest.raises(SourceUnavailable, match=r"Could not reach github.com \(no route\).*nothing was changed"):
        GithubReleases(asking(urllib.error.URLError("no route"))[0]).fetch()
    with pytest.raises(SourceUnavailable, match="Could not reach"):
        GithubReleases(asking(TimeoutError("slow"))[0]).fetch()


@pytest.mark.parametrize("body", [b"not json", b'{"message": "x"}', b"null"])
def test_an_answer_that_is_not_a_list_is_refused(body):
    with pytest.raises(SourceUnavailable, match="not a list of releases"):
        GithubReleases(asking(body)[0]).fetch()


def test_an_empty_list_is_a_valid_answer_no_release_yet():
    assert GithubReleases(asking(b"[]")[0]).fetch() == []


def test_a_test_cannot_reach_github_by_accident():
    with pytest.raises(AssertionError, match="tests may not ask GitHub"):
        GithubReleases().fetch()
