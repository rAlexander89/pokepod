"""The descriptor (pokepod-plugin.toml) and the Python manifest describe the same plugin, including where it comes from."""

import tomllib
from pathlib import Path

from pokepod_claude_code import Plugin

DESCRIPTOR = Path(__file__).resolve().parents[2] / "pokepod-plugin.toml"


def test_the_descriptor_matches_the_manifest():
    d = tomllib.loads(DESCRIPTOR.read_text())
    m = Plugin.manifest
    assert f"{d['author']['slug']}/{d['name']}" == m.name
    assert d["version"] == m.version and d["api"] == m.api
    assert tuple(d["provides"]) == m.provides
    assert d["source"] == m.source


def test_the_source_is_a_repository_url():
    assert Plugin.manifest.source.startswith("https://github.com/")
