"""Workspace config on disk: a JSON file of identifiers. Credentials come from the environment and are
never written here. The types and rules are in `pokepod.domain.workspace.config`."""

from __future__ import annotations

import json
import threading
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from pokepod.adapters.config import changes, home
from pokepod.domain.workspace.config import (  # noqa: F401
    BOARD_PROVIDERS, CONFIG_FORMAT_VERSION, REPO_NAME_RE, AgentsConfig, BoardLink, BotsConfig, PluginConfig, Config,
    ConfigError, ModelConfig, RepoLink, bundled_plugins,
)


@dataclass(frozen=True)
class ConfigUpgrade:
    path: Path
    from_version: int | None   # None when there was no file
    to_version: int
    backup: Path | None       # set when the file was rewritten


def upgrade_config(path: Path, clock: Callable[[], float] = time.time) -> ConfigUpgrade:
    """Bring the config file to the current format. A backup is written before the file is rewritten; a file
    already at the current format is left alone."""
    path = Path(path)
    if not path.exists():
        return ConfigUpgrade(path, None, CONFIG_FORMAT_VERSION, None)
    raw = json.loads(path.read_text())
    cfg = Config.from_dict(raw)  # refuses a file this pokepod cannot read
    if cfg.schema_version == CONFIG_FORMAT_VERSION:
        return ConfigUpgrade(path, cfg.schema_version, cfg.schema_version, None)
    from_version = cfg.schema_version
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(clock()))
    backup = path.with_name(f"{path.name}.bak-{stamp}")
    shutil.copy2(path, backup)
    cfg.schema_version = CONFIG_FORMAT_VERSION
    save(cfg, path)
    return ConfigUpgrade(path, from_version, CONFIG_FORMAT_VERSION, backup)


def default_path() -> Path:
    return home.config_path()


def load(path: Path) -> Config:
    """The config in the file, or a new one when there is no file. The plugins that ship with pokepod are on unless the
    file says `enabled: false` for them. A new one is manual: nothing starts by itself until the person chooses it (setup
    step 7 says exactly that). A file keeps what it says, so updating pokepod never changes how automatic an install is."""
    if not path.exists():
        cfg = Config()
    else:
        try:
            cfg = Config.from_dict(json.loads(path.read_text()))
        except (json.JSONDecodeError, KeyError) as e:
            raise ConfigError(f"{path} is not a valid workflow config: {e}") from e
    for name, on in bundled_plugins().items():
        cfg.plugins.setdefault(name, on)
    inside = home.runs_dir()
    if inside is not None and cfg.agents.runs_dir == AgentsConfig.runs_dir:  # POKEPOD_HOME: the default runs folder moves in with it
        cfg.agents.runs_dir = str(inside)
    return cfg


def save(cfg: Config, path: Path) -> None:
    after = cfg.to_dict()
    inside = home.runs_dir()
    if inside is not None and after.get("agents", {}).get("runs_dir") == str(inside):  # the default is saved as the default
        after["agents"]["runs_dir"] = AgentsConfig.runs_dir
    try:
        before = json.loads(path.read_text()) if path.exists() else None
    except (OSError, ValueError):
        before = None
    tmp = path.with_suffix(f"{path.suffix}.{os.getpid()}.{threading.get_ident()}.tmp")  # two saves at once never share one
    tmp.write_text(json.dumps(after, indent=2) + "\n")
    tmp.replace(path)
    if before is not None:  # for fix memory: what a person changed while a flag was open
        changes.record(path, before, after)
