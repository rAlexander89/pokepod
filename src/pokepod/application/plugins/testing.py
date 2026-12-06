"""Helpers for plugin authors' tests: load one plugin on its own and inspect what it registered."""

from __future__ import annotations

from pokepod.application.plugins.loader import LoadReport, load


def register(plugin) -> LoadReport:
    """Load one plugin as if it were installed and enabled. Raises if it was refused."""
    name = plugin.manifest.name
    report = load([(name, plugin)], enabled=[name])
    if name in report.rejected:
        raise AssertionError(f"{name} was refused: {report.rejected[name]}")
    return report
