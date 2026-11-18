"""Load bundles: check each manifest, order by requirements, register in that order, and report what was refused and why.

A bundle that fails a check is not loaded; the others still load. Nothing here imports a bundle or reads a file:
discovery hands over candidates, and the caller decides which are enabled.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping

from wf import plugin_api as api
from wf.application.plugins.registry import BundleHost, Registry


@dataclass
class LoadReport:
    loaded: list[str] = field(default_factory=list)              # in the order they were registered
    manifests: dict = field(default_factory=dict)                # bundle name -> its manifest, once loaded
    rejected: dict[str, str] = field(default_factory=dict)       # bundle name -> reason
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

    for name in list(plugins):  # a bundle whose requirement is missing or out of range cannot load
        problem = _requirement_problem(plugins[name], plugins)
        if problem:
            report.rejected[name] = problem
            del plugins[name]

    for name in _dependency_order(plugins, report):
        obj = plugins[name]
        try:
            obj.register(BundleHost(name, report.registry))
        except Exception as e:  # a bundle that fails to register is reported, and the others still load
            report.rejected[name] = f"failed to register: {e}"
            continue
        report.loaded.append(name)
        report.manifests[name] = obj.manifest
    return report


def _requirement_problem(plugin: api.Plugin, plugins: Mapping[str, api.Plugin]) -> str | None:
    for dep, spec in plugin.manifest.requires.items():
        if dep not in plugins:
            return f"requires {dep}, which is not installed and enabled"
        try:
            if not api.satisfies(plugins[dep].manifest.version, spec):
                return f"requires {dep} {spec}, but {plugins[dep].manifest.version} is installed"
        except ValueError as e:
            return str(e)
    return None


def _dependency_order(plugins: Mapping[str, api.Plugin], report: LoadReport) -> list[str]:
    """Requirements before the bundles that need them. A cycle rejects every bundle in it."""
    order: list[str] = []
    remaining = dict(plugins)
    while remaining:
        ready = sorted(name for name, p in remaining.items()
                       if all(dep in order for dep in p.manifest.requires))
        if not ready:
            for name in sorted(remaining):
                report.rejected[name] = "is part of a requirement cycle"
            break
        order.extend(ready)
        for name in ready:
            del remaining[name]
    return order
