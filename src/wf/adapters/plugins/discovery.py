"""Find installed bundles through the `wf.plugins` entry point group. Nothing is imported until it is discovered."""

from __future__ import annotations

from importlib.metadata import entry_points

from wf.application.plugins.loader import LoadReport, load

GROUP = "wf.plugins"


def discover(group: str = GROUP) -> tuple[list[tuple[str, object]], dict[str, str]]:
    """(candidates, broken): each installed entry point that loads, and the reason for each that does not."""
    found: list[tuple[str, object]] = []
    broken: dict[str, str] = {}
    for ep in entry_points(group=group):
        try:
            found.append((ep.name, ep.load()))
        except Exception as e:  # a broken installed package must not stop the others
            broken[ep.name] = f"could not load: {e}"
    return found, broken


def load_installed(enabled: list[str]) -> LoadReport:
    """Discover installed bundles and load the enabled ones."""
    candidates, broken = discover()
    return load(candidates, enabled=enabled, broken=broken)
