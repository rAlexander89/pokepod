"""Load plugins: check each manifest, register each one, and report what was refused and why.

A plugin that fails a check is not loaded; the others still load. Nothing here imports a plugin or reads a file:
discovery hands over candidates, and the caller decides which are enabled.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping

from pokepod import plugin_api as api
from pokepod.application.plugins.registry import PluginHost, Registry


@dataclass
class LoadReport:
    loaded: list[str] = field(default_factory=list)              # in the order they were registered
    manifests: dict = field(default_factory=dict)                # plugin name -> its manifest, once loaded
    rejected: dict[str, str] = field(default_factory=dict)       # plugin name -> reason
    registry: Registry = field(default_factory=Registry)


def load(candidates: Iterable[tuple[str, object]], *, enabled: Iterable[str], api_version: str = api.API_VERSION,
         broken: Mapping[str, str] | None = None) -> LoadReport:
    """`candidates` are (name, plugin) pairs as discovery found them. Only the names in `enabled` are considered.
    `broken` maps the names whose entry point could not be loaded to the reason; if enabled, they are rejected."""
    report = LoadReport()
    wanted = set(enabled)
    for name, reason in (broken or {}).items():
        if name in wanted:
            report.rejected[name] = reason
    plugins: dict[str, api.Plugin] = {}
    for name, obj in candidates:
        if name not in wanted or name in report.rejected:
            continue
        if not isinstance(obj, api.Plugin):
            report.rejected[name] = "entry point is not a plugin (needs a manifest and a register method)"
            continue
        m = obj.manifest
        if not m.source.startswith("https://"):
            report.rejected[name] = "declares no source repository URL (an https:// URL is required)"
            continue
        if m.name != name:
            report.rejected[name] = f"entry point is named {name!r} but its manifest says {m.name!r}"
            continue
        try:
            if not api.satisfies(api_version, m.api):
                report.rejected[name] = f"needs plugin API {m.api}; this core has {api_version}"
                continue
        except ValueError as e:
            report.rejected[name] = str(e)
            continue
        plugins[name] = obj

    for name in sorted(plugins):  # plugins are independent: no requirements, so no order beyond a stable one
        obj = plugins[name]
        try:
            obj.register(PluginHost(name, report.registry))
        except Exception as e:  # a plugin that fails to register is reported, and the others still load
            report.rejected[name] = f"failed to register: {e}"
            continue
        report.loaded.append(name)
        report.manifests[name] = obj.manifest
    return report
