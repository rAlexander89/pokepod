"""The engine has no default source control. A repo gets the one its user chose, or a forge that says why it cannot act."""

import pytest

from tests.builders import make_container
from pokepod.application.plugins.loader import load
from pokepod.domain.board.errors import BoardError
from pokepod_github import Plugin
from pokepod_github.forge import GitHub


def forge_for(tmp_path, repo, forge, plugins=None):
    c = make_container(tmp_path, repo=repo, forge=forge, plugins=plugins)
    with c.session() as s:
        return s.forge(c.settings())


def test_a_repo_with_no_choice_refuses_to_act(tmp_path, repo):
    f = forge_for(tmp_path, repo, "")
    with pytest.raises(BoardError, match="no source control chosen yet"):
        f.open_pr("acme/app", "pokepod/x", "t", "b", base="main")


def test_a_local_repo_has_no_source_control(tmp_path, repo):
    f = forge_for(tmp_path, repo, "local")
    with pytest.raises(BoardError, match="local only"):
        f.merge_pr("https://example.test/pr/1")


def test_a_chosen_source_control_is_the_installed_plugin(tmp_path, repo):
    report = load([("rAlexander89/github", Plugin())], enabled=["rAlexander89/github"])
    assert isinstance(forge_for(tmp_path, repo, "github", plugins=report), GitHub)


def test_a_github_repo_with_no_plugin_enabled_says_so(tmp_path, repo):
    from pokepod.application.plugins.loader import LoadReport
    f = forge_for(tmp_path, repo, "github", plugins=LoadReport())
    with pytest.raises(BoardError, match="'github' is not installed"):
        f.runs("acme/app", "main")


def test_a_source_control_that_is_not_installed_says_so(tmp_path, repo):
    f = forge_for(tmp_path, repo, "bitbucket")
    with pytest.raises(BoardError, match="'bitbucket' is not installed"):
        f.runs("acme/app", "main")


def test_an_unknown_name_in_the_config_is_refused_by_the_config(tmp_path):
    from pokepod.domain.workspace.config import Config, ConfigError
    with pytest.raises(ConfigError, match="source control name"):
        Config().add_repo("app", "/tmp/app", forge="Not A Name")
