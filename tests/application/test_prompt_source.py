"""Where the runs get their instructions: the agents table when the agents plugin is enabled, the prompts folder when not."""

from tests.builders import make_container
from pokepod.adapters.runner.prompts import FilePromptLibrary
from pokepod.application.plugins.loader import LoadReport, load
from pokepod_agents import IDENTITY, Plugin


def test_with_the_agents_plugin_the_runs_read_the_table(tmp_path, repo):
    report = load([(IDENTITY, Plugin())], enabled=[IDENTITY])
    c = make_container(tmp_path, repo=repo, plugins=report)
    with c.session() as s:
        lib = s.prompt_library()
        assert lib.role_prompt("dev").startswith("# Dev agent: system prompt")


def test_a_missing_agent_is_a_missing_prompt_as_it_was_before(tmp_path, repo):
    import pytest
    report = load([(IDENTITY, Plugin())], enabled=[IDENTITY])
    c = make_container(tmp_path, repo=repo, plugins=report)
    with c.session() as s:
        with pytest.raises(FileNotFoundError, match="no prompt for role 'nobody'"):
            s.prompt_library().role_prompt("nobody")


def test_without_the_plugin_the_runs_read_the_prompts_folder(tmp_path, repo):
    c = make_container(tmp_path, repo=repo, plugins=LoadReport())
    with c.session() as s:
        assert isinstance(s.prompt_library(), FilePromptLibrary)


def test_the_definitions_grants_are_the_roles_grants(tmp_path, repo):
    import pytest
    report = load([(IDENTITY, Plugin())], enabled=[IDENTITY])
    c = make_container(tmp_path, repo=repo, plugins=report)
    with c.session() as s:
        lib = s.prompt_library()
        assert lib.tool_grants("dev") == ()  # the seeds grant nothing until they are set
        with pytest.raises(FileNotFoundError, match="no prompt for role 'nobody'"):
            lib.tool_grants("nobody")


def test_without_the_plugin_no_grants_are_known(tmp_path, repo):
    c = make_container(tmp_path, repo=repo, plugins=LoadReport())
    with c.session() as s:
        assert s.prompt_library().tool_grants("dev") is None
