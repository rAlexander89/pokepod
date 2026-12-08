"""The files of a ticket's agent runs, `<runs dir>/runs/<KEY>/<role>-<time>/`, read a window at a time.

A run's output can be tens of megabytes and still growing, so only a bounded window is ever loaded. The key and the run
id come from a URL: each is matched against its shape, and the file they lead to must resolve to exactly that place, so
neither a ".." nor a symlink can leave the runs directory. Only the output, the error log and the browser check's own
files (its report, screenshots and log excerpts in `browser/`) can be read; the folder also holds the gateway's config,
which carries the run's secrets.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path

from pokepod.application.ports.execution import OutputPage, RunFolder
from pokepod.domain.shared.ticket_key import TicketKey

FILES = ("output.jsonl", "stderr.log")
RUN_ID = re.compile(r"([a-z][a-z0-9_]{0,40})-([0-9]{1,12})")
BROWSER_FILE = re.compile(r"report\.json|server-(?:before|after)\.log|(?:before|after|diff)-t[0-9]{1,2}-[a-z0-9_-]{1,40}\.png")
MAX_BYTES = 1_000_000  # one window
MAX_LINES = 2000
_BLOCK = 65_536


class RunOutputFiles:
    def __init__(self, runs_dir: Path):
        self._root = Path(runs_dir) / "runs"

    def _folder(self, key: str, run_id: str) -> Path | None:
        if not TicketKey.is_valid(key) or not RUN_ID.fullmatch(run_id):
            return None
        folder = self._root / key / run_id
        return folder if folder.is_dir() and folder.resolve() == self._root.resolve() / key / run_id else None

    def runs(self, key: str) -> list[RunFolder]:
        if not TicketKey.is_valid(key) or not (self._root / key).is_dir():
            return []
        found = []
        for entry in (self._root / key).iterdir():
            folder = self._folder(key, entry.name)
            if folder is None or entry.name.startswith("pokerun-"):  # a PokeRun's browser files, not an agent run
                continue
            output = folder / "output.jsonl"
            role, started = RUN_ID.fullmatch(entry.name).groups()
            there = output.is_file()
            stat = (output if there else folder).stat()
            found.append(RunFolder(entry.name, role, int(started), stat.st_mtime, stat.st_size if there else 0))
        return sorted(found, key=lambda r: (r.started_at, r.run_id), reverse=True)

    def path(self, key: str, run_id: str, name: str) -> Path | None:
        folder = self._folder(key, run_id)
        if folder is None or name not in FILES:
            return None
        file = folder / name
        return file if file.is_file() and file.resolve() == folder.resolve() / name else None

    def browser_file(self, key: str, run_id: str, name: str) -> Path | None:
        """One file of the run's browser check, or None for any other name or a link that leads elsewhere."""
        folder = self._folder(key, run_id)
        if folder is None or not BROWSER_FILE.fullmatch(name):
            return None
        file = folder / "browser" / name
        return file if file.is_file() and file.resolve() == folder.resolve() / "browser" / name else None

    def browser_report(self, key: str, run_id: str) -> dict | None:
        file = self.browser_file(key, run_id, "report.json")
        try:
            return None if file is None else json.loads(file.read_text())
        except (OSError, ValueError):
            return None

    def browser_bundle(self, key: str, run_id: str) -> bytes | None:
        """The whole browser check as a zip."""
        folder = self._folder(key, run_id)
        if folder is None or self.browser_file(key, run_id, "report.json") is None:
            return None
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
            for entry in sorted((folder / "browser").iterdir()):
                file = self.browser_file(key, run_id, entry.name)
                if file is not None:
                    bundle.write(file, entry.name)
        return out.getvalue()

    def read(self, key: str, run_id: str, *, name: str = "output.jsonl", after: int | None = None,
             before: int | None = None, finished: bool = False, max_bytes: int = MAX_BYTES,
             max_lines: int = MAX_LINES) -> OutputPage | None:
        file = self.path(key, run_id, name)
        if file is None:
            return None
        size = file.stat().st_size
        with file.open("rb") as f:
            if after is None:
                return _backward(f, size, size if before is None else max(0, min(before, size)), finished, max_bytes, max_lines)
            return _forward(f, size, max(0, min(after, size)), finished, max_bytes, max_lines)


def _split(data: bytes, offset: int) -> list[tuple[int, str]]:
    """Each line of `data`, which starts at `offset`, with where it starts."""
    pieces = data.split(b"\n")
    if pieces[-1] == b"":
        pieces.pop()
    lines = []
    for piece in pieces:
        lines.append((offset, piece.decode(errors="replace")))
        offset += len(piece) + 1
    return lines


def _forward(f, size: int, start: int, finished: bool, max_bytes: int, max_lines: int) -> OutputPage:
    f.seek(start)
    data = f.read(min(max_bytes, size - start))
    reached = start + len(data) >= size
    whole = data if reached and finished else data[:data.rfind(b"\n") + 1]
    if not whole:
        if reached:  # nothing new, or a line still being written
            return OutputPage([], start, start)
        end = _line_end(f, start + len(data), size)  # one line bigger than the window
        if end is None:
            if not finished:
                return OutputPage([], start, start)
            end = size
        return OutputPage([(start, None)], start, end, more=end < size)
    lines = _split(whole, start)
    end = start + len(whole)
    if len(lines) > max_lines:
        end, lines = lines[max_lines][0], lines[:max_lines]
    return OutputPage(lines, start, end, more=end < size and (not reached or len(whole) == len(data)))


def _backward(f, size: int, end: int, finished: bool, max_bytes: int, max_lines: int) -> OutputPage:
    if end == size and end and not finished:  # drop a line still being written
        f.seek(end - 1)
        if f.read(1) != b"\n":
            end = _line_start(f, end)
    if end <= 0:
        return OutputPage([], 0, 0)
    start = max(0, end - max_bytes)
    f.seek(max(0, start - 1))
    data = f.read(end - max(0, start - 1))
    if start > 0:  # begin at a line: the byte before the window says whether it already does
        cut = data.find(b"\n")
        if cut < 0 or cut == len(data) - 1:  # one line bigger than the window ends here
            first = _line_start(f, end - 1)
            return OutputPage([(first, None)], first, end)
        start, data = start - 1 + cut + 1, data[cut + 1:]
    lines = _split(data, start)[-max_lines:]
    return OutputPage(lines, lines[0][0] if lines else end, end)


def _line_end(f, offset: int, size: int) -> int | None:
    """The offset just after the next newline, found a block at a time."""
    f.seek(offset)
    while offset < size:
        block = f.read(_BLOCK)
        if not block:
            break
        at = block.find(b"\n")
        if at >= 0:
            return offset + at + 1
        offset += len(block)
    return None


def _line_start(f, offset: int) -> int:
    """Where the line holding the byte before `offset` begins."""
    while offset > 0:
        step = min(_BLOCK, offset)
        f.seek(offset - step)
        at = f.read(step).rfind(b"\n")
        if at >= 0:
            return offset - step + at + 1
        offset -= step
    return 0
