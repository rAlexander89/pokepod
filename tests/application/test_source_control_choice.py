"""The engine has no default source control. A repo gets the one its user chose, or a forge that says why it cannot act."""

import pytest

from tests.builders import make_container
from wf.adapters.forge.forge import GitHub
from wf.domain.board.errors import BoardError


def forge_for(tmp_path, repo, forge):
    c = make_container(tmp_path, repo=repo, forge=forge)
    with c.session() as s:
        return s.forge(c.settings())


def test_a_repo_with_no_choice_refuses_to_act(tmp_path, repo):
    f = forge_for(tmp_path, repo, "")
    with pytest.raises(BoardError, match="no source control chosen yet"):
        f.open_pr("acme/app", "wf/x", "t", "b", base="main")


def test_a_local_repo_has_no_source_control(tmp_path, repo):
    f = forge_for(tmp_path, repo, "local")
    with pytest.raises(BoardError, match="local only"):
        f.merge_pr("https://example.test/pr/1")


def test_a_chosen_built_in_source_control_is_used(tmp_path, repo):
    assert isinstance(forge_for(tmp_path, repo, "github"), GitHub)


def test_a_source_control_that_is_not_installed_says_so(tmp_path, repo):
    f = forge_for(tmp_path, repo, "bitbucket")
    with pytest.raises(BoardError, match="'bitbucket' is not installed"):
        f.runs("acme/app", "main")


def test_an_unknown_name_in_the_config_is_refused_by_the_config(tmp_path):
    from wf.domain.workspace.config import Config, ConfigError
    with pytest.raises(ConfigError, match="source control name"):
        Config().add_repo("app", "/tmp/app", forge="Not A Name")
