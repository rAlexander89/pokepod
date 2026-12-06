"""The descriptor (pokepod-plugin.toml) and the Python manifest describe the same plugin, including where it comes from."""

import tomllib
from pathlib import Path

from pokepod_jira import Plugin

DESCRIPTOR = Path(__file__).resolve().parents[2] / "pokepod-plugin.toml"
PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def test_the_descriptor_matches_the_manifest():
    d = tomllib.loads(DESCRIPTOR.read_text())
    m = Plugin.manifest
    assert f"{d['author']['slug']}/{d['name']}" == m.name
    assert d["version"] == m.version and d["api"] == m.api
    assert tuple(d["provides"]) == m.provides
    assert d["source"] == m.source


def test_the_descriptor_declares_the_agent_run_and_the_connector():
    d = tomllib.loads(DESCRIPTOR.read_text())
    assert d["capabilities"] == ["agent-run", "connector:atlassian"]
    assert d["provides"] == ["ItemSource", "SprintManager", "TrackerClient"]


def test_the_source_is_a_repository_url():
    assert Plugin.manifest.source == "https://github.com/rAlexander89/pokepod-plugin-jira"


def test_the_entry_point_names_the_identity_and_the_plugin():
    project = tomllib.loads(PYPROJECT.read_text())["project"]
    assert project["entry-points"]["pokepod.plugins"] == {"rAlexander89.jira": "pokepod_jira:Plugin"}
