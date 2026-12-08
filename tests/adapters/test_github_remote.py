import pytest

from pokepod.adapters.workspace.onboarding import github_remote
from tests.builders import git, make_repo


@pytest.mark.parametrize("url, found", [
    ("git@github.com:acme/api.git", "acme/api"),
    ("https://github.com/acme/api", "acme/api"),
    ("https://someone:secret@github.com/acme/api.git", "acme/api"),
    ("ssh://git@github.com:22/acme/api.git", "acme/api"),
    ("git@github.com-work:acme/api.git", "acme/api"),
    ("https://gitlab.com/acme/api.git", ""),
    ("https://github.com.evil.example/acme/api.git", ""),
    ("https://evil.example/github.com/acme/api.git", ""),
])
def test_only_an_origin_on_github_counts(tmp_path, url, found):
    repo = make_repo(tmp_path / "repo")
    git(["remote", "add", "origin", url], repo)
    assert github_remote(str(repo)) == found
