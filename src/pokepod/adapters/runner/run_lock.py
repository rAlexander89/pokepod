"""One agent run per ticket at a time, across every process, with a lock file per ticket."""

from __future__ import annotations

import fcntl
import tempfile
from pathlib import Path


class FileRunLock:
    def __init__(self, directory: Path | None = None):
        self._dir = Path(directory) if directory else Path(tempfile.gettempdir())
        self._held: dict[str, object] = {}

    def acquire(self, key: str) -> bool:
        """True if this caller now holds the ticket's run. False if another run on it is in progress."""
        handle = open(self._dir / f"pokepod-run-{key}.lock", "w")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            return False
        self._held[key] = handle
        return True

    def release(self, key: str) -> None:
        handle = self._held.pop(key, None)
        if handle is not None:
            fcntl.flock(handle, fcntl.LOCK_UN)
            handle.close()
