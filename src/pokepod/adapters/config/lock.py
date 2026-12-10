"""pokepod.lock: the exact core and plugin versions an install ran with, so the same install can be reproduced.

Written by `pokepod lock` from the plugins that actually loaded. It holds versions only; no settings, no credentials.
"""

from __future__ import annotations

import importlib.metadata
import json
from pathlib import Path
from typing import Mapping

LOCK_FORMAT_VERSION = 1


def core_version() -> str:
    """The installed version of this package. Development checkouts that are not installed report 0+unknown."""
    try:
        return importlib.metadata.version("pokepod")
    except importlib.metadata.PackageNotFoundError:
        return "0+unknown"


def source_version() -> str:
    """The version the source tree says (pyproject.toml, the one place it is written), or '' when there is no source tree
    beside the code (a wheel). It differs from `core_version` right after a checkout moved and before the reinstall."""
    from pokepod.domain.workspace import release
    for parent in Path(__file__).resolve().parents:
        pyproject = parent / "pyproject.toml"
        if pyproject.is_file():
            try:
                text = pyproject.read_text(encoding="utf-8")
            except OSError:
                return ""
            if 'name = "pokepod"' in text:
                return release.pyproject_version(text)
            return ""
    return ""


def write_lock(path: Path, *, core: str, plugin_api: str, plugins: Mapping[str, tuple[str, str, str]]) -> None:
    """`plugins` maps each loaded plugin to (its version, the plugin API range it declared, its source URL)."""
    data = {
        "lock_format": LOCK_FORMAT_VERSION,
        "core": {"version": core, "plugin_api": plugin_api},
        "plugins": {name: {"version": v, "api": api, "source": src}
                    for name, (v, api, src) in sorted(plugins.items())},
    }
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def read_lock(path: Path) -> dict | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    if data.get("lock_format") != LOCK_FORMAT_VERSION:
        raise ValueError(f"{path} has lock format {data.get('lock_format')!r}; this pokepod reads {LOCK_FORMAT_VERSION}")
    return data
