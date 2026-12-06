"""Find installed plugins through the `pokepod.plugins` entry point group. Nothing is imported until it is discovered."""

from __future__ import annotations

from importlib.metadata import entry_points

from pokepod.application.plugins.loader import LoadReport, load

GROUP = "pokepod.plugins"


def identity_of(entry_name: str) -> str:
    """An entry point's name written as the plugin's identity: "rAlexander89.github" is "rAlexander89/github".
    The author's name cannot contain a dot, so only the first dot is the separator. Names with no dot, such as
    "pokepod-example", are their own identity."""
    return entry_name.replace(".", "/", 1)


def discover(group: str = GROUP) -> tuple[list[tuple[str, object]], dict[str, str]]:
    """(candidates, broken), keyed by identity: each installed entry point that loads, and the reason for each that
    does not."""
    found: list[tuple[str, object]] = []
    broken: dict[str, str] = {}
    for ep in entry_points(group=group):
        identity = identity_of(ep.name)
        if any(identity == name for name, _ in found) or identity in broken:  # the same plugin installed twice
            continue
        try:
            target = ep.load()
            found.append((identity, target() if isinstance(target, type) else target))  # an entry point names the class
        except Exception as e:  # a broken installed package must not stop the others
            broken[identity] = f"could not load: {e}"
    return found, broken


def load_installed(enabled: list[str]) -> LoadReport:
    """Discover installed plugins and load the enabled ones. An enabled plugin that is not installed is refused,
    so a lock or a status never quietly leaves out something the config asked for."""
    candidates, broken = discover()
    present = {name for name, _ in candidates} | set(broken)
    from pokepod.domain.workspace.config import BUNDLED_PLUGINS  # these ship in this package, and start on
    missing = {name: "enabled in the config but not installed" for name in enabled
               if name not in present and name not in BUNDLED_PLUGINS}
    return load(candidates, enabled=enabled, broken={**broken, **missing})


def load_for_config(cfg) -> LoadReport:
    """Load what the config enables. The plugins the config names come from the config alone."""
    return load_installed(cfg.enabled_plugins())


def installed_names(group: str = GROUP) -> list[str]:
    return sorted(identity_of(ep.name) for ep in entry_points(group=group))
