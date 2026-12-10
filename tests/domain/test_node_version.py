"""Which Node a repo asks for, and whether the machine's Node is it. An unknown is never reported as a mismatch."""
import pytest

from pokepod.domain.workspace import node_version as nv


def reader(files):
    return lambda path: files.get(path, "")


@pytest.mark.parametrize("files, root, want", [
    ({".nvmrc": "v20.11.0\n"}, "", {"spec": "v20.11.0", "source": ".nvmrc"}),
    ({".node-version": "# the version\n22\n"}, "", {"spec": "22", "source": ".node-version"}),
    ({".tool-versions": "python 3.12\nnodejs 20.9.0\n"}, "", {"spec": "20.9.0", "source": ".tool-versions"}),
    ({"package.json": '{"volta": {"node": "20.10.0"}, "engines": {"node": ">=18"}}'}, "",
     {"spec": "20.10.0", "source": "package.json (volta.node)"}),
    ({"package.json": '{"engines": {"node": ">=18 <21"}}'}, "", {"spec": ">=18 <21", "source": "package.json (engines.node)"}),
    # the app's own folder is read before the repo root
    ({".nvmrc": "18", "apps/link/.nvmrc": "22"}, "apps/link", {"spec": "22", "source": "apps/link/.nvmrc"}),
    ({".nvmrc": "18"}, "apps/link", {"spec": "18", "source": ".nvmrc"}),
    ({}, "", None),
    ({"package.json": "not json"}, "", None),
])
def test_wanted_reads_the_first_file_that_names_a_version(files, root, want):
    assert nv.wanted(root, reader(files)) == want


@pytest.mark.parametrize("actual, spec, ok", [
    ("v20.11.1", "20", True), ("v20.11.1", "v20.11.0", False), ("v20.11.1", "20.11", True), ("v20.11.1", "20.x", True),
    ("v18.19.0", "20", False), ("v22.1.0", ">=20", True), ("v18.0.0", ">=20", False), ("v20.5.0", ">=18 <21", True),
    ("v21.0.0", ">=18 <21", False), ("v20.5.0", "^20.1.0", True), ("v21.0.0", "^20.1.0", False), ("v20.0.5", "^20.1.0", False),
    ("v20.5.3", "~20.5.0", True), ("v20.6.0", "~20.5.0", False), ("v18.1.0", "18 || 20", True), ("v19.0.0", "18 || 20", False),
    ("v20.1.0", "18 - 20", True), ("v22.0.0", "18 - 20", False), ("v20.1.0", ">= 20", True),
])
def test_a_version_meets_a_spec_or_does_not(actual, spec, ok):
    assert nv.satisfies(nv.parse_actual(actual), spec) is ok


@pytest.mark.parametrize("spec", ["lts/*", "lts/iron", "latest", "node", "stable", "", "banana"])
def test_a_spec_that_cannot_be_read_exactly_says_nothing(spec):
    assert nv.satisfies((20, 1, 0), spec) is None


def test_parse_actual_reads_node_version_output_only():
    assert nv.parse_actual("v20.11.1\n") == (20, 11, 1)
    assert nv.parse_actual("") is None and nv.parse_actual("command not found") is None
