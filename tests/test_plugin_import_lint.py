"""A plugin's code imports from pokepod only pokepod.plugin_api. Its tests may use the core: they check the plugin, and the
core is the thing it runs in."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "plugins"
ALLOWED = ("pokepod.plugin_api",)


def plugin_source_files():
    for path in PLUGINS.rglob("*.py"):
        if "tests" in path.parts or "__pycache__" in path.parts:
            continue
        yield path


def pokepod_imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "pokepod" or alias.name.startswith("pokepod."):
                    yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module == "pokepod":
                for alias in node.names:
                    yield f"pokepod.{alias.name}"
            elif node.module.startswith("pokepod."):
                yield node.module


def test_every_plugin_imports_only_the_plugin_api_from_pokepod():
    breaches = {}
    for path in plugin_source_files():
        bad = [name for name in pokepod_imports(ast.parse(path.read_text()))
               if not any(name == a or name.startswith(a + ".") for a in ALLOWED)]
        if bad:
            breaches[str(path.relative_to(ROOT))] = bad
    assert not breaches, breaches
