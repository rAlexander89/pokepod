"""POKEPOD_HOME: one directory that holds everything a Pokepod install keeps, so a throwaway install can be made and
removed without touching the real one.

With it set, the database, the config, the run folders and the record of started apps live under it. The older
variables still win when they are set: POKEPOD_DB, POKEPOD_CONFIG and POKEPOD_STARTED_DIR, and a runs folder a person
chose in the config. Without it nothing changes.
"""

from __future__ import annotations

import os
from pathlib import Path

DB_NAME, CONFIG_NAME, RUNS_NAME, STARTED_NAME = "pokepod.sqlite", "workflow.json", "runs", "started"


def home() -> Path | None:
    given = os.environ.get("POKEPOD_HOME", "").strip()
    return Path(given).expanduser() if given else None


def db_path() -> Path:
    if os.environ.get("POKEPOD_DB"):
        return Path(os.environ["POKEPOD_DB"])
    h = home()
    return h / DB_NAME if h else Path(DB_NAME)


def config_path() -> Path:
    if os.environ.get("POKEPOD_CONFIG"):
        return Path(os.environ["POKEPOD_CONFIG"])
    h = home()
    return h / CONFIG_NAME if h else Path(CONFIG_NAME)


def runs_dir() -> Path | None:
    h = home()
    return h / RUNS_NAME if h else None


def started_dir() -> Path | None:
    if os.environ.get("POKEPOD_STARTED_DIR"):
        return Path(os.environ["POKEPOD_STARTED_DIR"])
    h = home()
    return h / STARTED_NAME if h else None
