"""Find installed plugins through the `wf.plugins` entry point group. Nothing is imported until it is discovered."""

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
    """Discover installed plugins and load the enabled ones. An enabled plugin that is not installed is refused,
    so a lock or a status never quietly leaves out something the config asked for."""
    candidates, broken = discover()
    present = {name for name, _ in candidates} | set(broken)
    missing = {name: "enabled in the config but not installed" for name in enabled if name not in present}
    return load(candidates, enabled=enabled, broken={**broken, **missing})


def load_for_config(cfg) -> LoadReport:
    """Load what the config enables. The plugins the config names come from the config alone."""
    return load_installed(cfg.enabled_plugins())


def installed_names(group: str = GROUP) -> list[str]:
    return sorted(ep.name for ep in entry_points(group=group))
