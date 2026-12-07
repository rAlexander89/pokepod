"""Reading a unified diff into a structure a page can show: files, hunks, lines with their numbers and kind.

Pure: text in, dataclasses out. No I/O, no HTML. The template escapes every piece of text it prints.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

ADD, DEL, CTX = "add", "del", "ctx"
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")
TOKEN = re.compile(r"\w+|\s+|[^\w\s]")
MAX_WORD_LINE = 400  # past this, a line is not compared word by word


@dataclass
class Line:
    kind: str                         # add, del or ctx
    text: str                         # without the leading +, - or space
    old: int | None = None            # the line's number in the old file (None for an added line)
    new: int | None = None            # the line's number in the new file (None for a removed line)
    marker: str = " "                 # + - or a space, shown in the gutter so color is not the only cue
    no_newline: bool = False          # git said "\ No newline at end of file" after this line
    words: list | None = None         # [(text, changed)] when this line pairs with its opposite


@dataclass
class Hunk:
    header: str                       # the raw @@ line
    context: str                      # the function or section text git printed after the numbers
    old_start: int
    new_start: int
    lines: list = field(default_factory=list)
    rows: list = field(default_factory=list)  # side by side: [(left Line | None, right Line | None)]


@dataclass
class FileDiff:
    old_path: str
    new_path: str
    status: str = "modified"          # modified, added, deleted, renamed, copied
    binary: bool = False
    hunks: list = field(default_factory=list)
    adds: int = 0
    dels: int = 0
    similarity: str = ""
    mode_note: str = ""

    @property
    def path(self) -> str:
        return self.old_path if self.status == "deleted" else self.new_path

    @property
    def renamed(self) -> bool:
        return self.old_path != self.new_path and self.status in ("renamed", "copied")

    @property
    def title(self) -> str:
        return f"{self.old_path} -> {self.new_path}" if self.renamed else self.path

    @property
    def deleted_only(self) -> bool:
        return self.status == "deleted" or (self.dels > 0 and self.adds == 0)

    @property
    def pure_rename(self) -> bool:
        return self.renamed and not self.hunks and not self.binary

    @property
    def changed(self) -> int:
        return self.adds + self.dels

    @property
    def note(self) -> str:
        if self.binary:
            return "Binary file: no text to show" + (f" ({self.status})" if self.status != "modified" else "")
        if self.pure_rename:
            return f"Renamed with no change to the contents{(' (' + self.similarity + ' similar)') if self.similarity else ''}"
        if not self.hunks:
            return self.mode_note or "No content changes"
        return ""


@dataclass
class Diff:
    files: list = field(default_factory=list)

    @property
    def adds(self) -> int:
        return sum(f.adds for f in self.files)

    @property
    def dels(self) -> int:
        return sum(f.dels for f in self.files)


def _unquote(path: str) -> str:
    path = path.split("\t")[0]
    return path[1:-1] if len(path) >= 2 and path[0] == path[-1] == '"' else path


def _strip(path: str) -> str:
    path = _unquote(path)
    return path[2:] if path[:2] in ("a/", "b/") else path


def _paths_from_header(line: str) -> tuple[str, str]:
    """`diff --git a/x b/y`: the two paths. A path may hold a space, so split where both halves agree."""
    rest = line[len("diff --git "):]
    if rest.startswith('"') or ' "' in rest:
        parts = re.findall(r'"(?:[^"\\]|\\.)*"|\S+', rest)
        if len(parts) == 2:
            return _strip(parts[0]), _strip(parts[1])
    if rest.startswith("a/") and " b/" in rest:
        for i in (m.start() for m in re.finditer(" b/", rest)):
            left, right = rest[2:i], rest[i + 3:]
            if left == right:
                return left, right
        i = rest.index(" b/")
        return rest[2:i], rest[i + 3:]
    half = rest.split(" ")
    return (_strip(half[0]), _strip(half[-1])) if half else ("", "")


def parse(text: str) -> Diff:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    diff = Diff()
    f: FileDiff | None = None
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if line.startswith("diff --git "):
            old, new = _paths_from_header(line)
            f = FileDiff(old_path=old, new_path=new)
            diff.files.append(f)
            i += 1
            continue
        if f is None:
            i += 1
            continue
        m = HUNK.match(line)
        if m and not f.binary:
            old_start, new_start = int(m[1]), int(m[3])
            old_n = int(m[2]) if m[2] is not None else 1
            new_n = int(m[4]) if m[4] is not None else 1
            hunk = Hunk(header=line, context=m[5].strip(), old_start=old_start, new_start=new_start)
            f.hunks.append(hunk)
            o, nw = old_start, new_start
            i += 1
            while i < n and (old_n > 0 or new_n > 0 or lines[i].startswith("\\")):
                body = lines[i]
                if body.startswith("\\"):
                    if hunk.lines:
                        hunk.lines[-1].no_newline = True
                    i += 1
                    continue
                tag, rest = body[:1], body[1:]
                if tag == "+":
                    hunk.lines.append(Line(ADD, rest, None, nw, "+"))
                    nw += 1
                    new_n -= 1
                    f.adds += 1
                elif tag == "-":
                    hunk.lines.append(Line(DEL, rest, o, None, "-"))
                    o += 1
                    old_n -= 1
                    f.dels += 1
                else:  # a context line; an empty line stands for an empty context line
                    hunk.lines.append(Line(CTX, rest, o, nw, " "))
                    o += 1
                    nw += 1
                    old_n -= 1
                    new_n -= 1
                i += 1
            continue
        if line.startswith("new file mode"):
            f.status = "added"
        elif line.startswith("deleted file mode"):
            f.status = "deleted"
        elif line.startswith("rename from "):
            f.status, f.old_path = "renamed", _unquote(line[12:])
        elif line.startswith("rename to "):
            f.status, f.new_path = "renamed", _unquote(line[10:])
        elif line.startswith("copy from "):
            f.status, f.old_path = "copied", _unquote(line[10:])
        elif line.startswith("copy to "):
            f.status, f.new_path = "copied", _unquote(line[8:])
        elif line.startswith("similarity index "):
            f.similarity = line[len("similarity index "):]
        elif line.startswith("old mode "):
            f.mode_note = f"Mode changed from {line[9:]}"
        elif line.startswith("new mode ") and f.mode_note:
            f.mode_note += f" to {line[9:]}"
        elif line.startswith("Binary files ") or line.startswith("GIT binary patch"):
            f.binary = True
        elif line.startswith("--- "):
            if line[4:].startswith("/dev/null"):
                f.status = "added"
            elif f.status != "renamed":
                f.old_path = _strip(line[4:])
        elif line.startswith("+++ "):
            if line[4:].startswith("/dev/null"):
                f.status = "deleted"
            elif f.status != "renamed":
                f.new_path = _strip(line[4:])
        i += 1
    return diff


def _tokens(text: str) -> list[str]:
    return TOKEN.findall(text)


def _spans(tokens: list[str], keep: set[int]) -> list[tuple[str, bool]]:
    out: list[tuple[str, bool]] = []
    for idx, tok in enumerate(tokens):
        changed = idx not in keep
        if out and out[-1][1] == changed:
            out[-1] = (out[-1][0] + tok, changed)
        else:
            out.append((tok, changed))
    return out


def mark_words(hunk: Hunk) -> None:
    """Pair each run of removed lines with the added lines after it, and mark the words that differ."""
    ls = hunk.lines
    i = 0
    while i < len(ls):
        if ls[i].kind != DEL:
            i += 1
            continue
        j = i
        while j < len(ls) and ls[j].kind == DEL:
            j += 1
        k = j
        while k < len(ls) and ls[k].kind == ADD:
            k += 1
        for d, a in zip(ls[i:j], ls[j:k]):
            if len(d.text) > MAX_WORD_LINE or len(a.text) > MAX_WORD_LINE:
                continue
            ta, tb = _tokens(d.text), _tokens(a.text)
            sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
            if sm.ratio() < 0.3:
                continue  # unrelated lines: highlighting all of both says nothing
            ka, kb = set(), set()
            for x, y, size in sm.get_matching_blocks():
                ka.update(range(x, x + size))
                kb.update(range(y, y + size))
            d.words, a.words = _spans(ta, ka), _spans(tb, kb)
        i = k if k > j else j


def split_rows(hunk: Hunk) -> list[tuple[Line | None, Line | None]]:
    """The hunk as left and right cells: a run of removed lines beside the added lines that follow it."""
    rows: list[tuple[Line | None, Line | None]] = []
    ls = hunk.lines
    i = 0
    while i < len(ls):
        if ls[i].kind == CTX:
            rows.append((ls[i], ls[i]))
            i += 1
            continue
        dels, adds = [], []
        while i < len(ls) and ls[i].kind == DEL:
            dels.append(ls[i])
            i += 1
        while i < len(ls) and ls[i].kind == ADD:
            adds.append(ls[i])
            i += 1
        for x in range(max(len(dels), len(adds))):
            rows.append((dels[x] if x < len(dels) else None, adds[x] if x < len(adds) else None))
    return rows


def prepare(f: FileDiff, split: bool) -> None:
    for h in f.hunks:
        mark_words(h)
        if split:
            h.rows = split_rows(h)
