"""Commands shown to a person must run as written (issue 130). Pure.

Messages name commands as `pokepod model set ...`. In a normal terminal that fails when `pokepod` lives in a project's
`.venv/bin` and is not on PATH, or when the install keeps its data somewhere other than the default (POKEPOD_HOME). So
every place that shows a command passes the text through `shown`, which spells the start of each `pokepod ...` command
as the running install's own entry, with the variables that install needs in front of it.

Three shapes are rewritten, and only these, so prose that merely says "pokepod" is left alone:
  `pokepod app find`                  a command in backticks
  <code>pokepod app find</code>       a command in a page
  a line of a <pre> block that begins with pokepod

Writing the entry twice is harmless: the rewritten text no longer begins with the bare word.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

# The variables that point an install at its own data. A command that is run in another shell needs them, or it works on
# the default install instead of this one.
ENV_NAMES = ("POKEPOD_HOME", "POKEPOD_DB", "POKEPOD_CONFIG", "POKEPOD_STARTED_DIR")


@dataclass(frozen=True)
class Entry:
    """How the running install is started: `run` is what to type in place of the word pokepod, already quoted for a
    shell, and `env` the variables to put in front of it."""
    run: str = "pokepod"
    env: tuple = ()  # ((name, value), ...)

    @property
    def prefix(self) -> str:
        return " ".join(f"{k}={shlex.quote(v)}" for k, v in self.env)

    @property
    def start(self) -> str:
        """What replaces the word pokepod: the variables, then the entry."""
        return f"{self.prefix} {self.run}".strip()

    @property
    def is_bare(self) -> bool:
        return self.run == "pokepod" and not self.env

    def command(self, args: str = "") -> str:
        return f"{self.start} {args}".strip()


_ASSIGN = r"(?:[A-Z][A-Z0-9_]*=\S+ )*"
_TICK = re.compile(r"`(" + _ASSIGN + r")pokepod((?: [^`\n]*)?)`")
_CODE = re.compile(r"<code>(" + _ASSIGN + r")pokepod((?: [^<\n]*)?)</code>")
_PRE = re.compile(r"(<pre[^>]*>)(.*?)(</pre>)", re.S)
_LINE = re.compile(r"(?m)^([ \t]*)(" + _ASSIGN + r")pokepod( .*)$")


def _swap(entry: Entry):
    def fix(assigned: str, rest: str) -> str:
        # Variables the text already names (a placeholder such as POKEPOD_HOME=...) are the writer's own: keep them.
        return (assigned + entry.run if assigned else entry.start) + rest
    return fix


def shown(text: str, entry: Entry) -> str:
    """The text with each command spelled so it runs from any shell."""
    if entry.is_bare or "pokepod" not in text:
        return text
    fix = _swap(entry)
    text = _TICK.sub(lambda m: "`" + fix(m.group(1), m.group(2)) + "`", text)
    text = _CODE.sub(lambda m: "<code>" + fix(m.group(1), m.group(2)) + "</code>", text)
    return _PRE.sub(lambda b: b.group(1) + _LINE.sub(lambda m: m.group(1) + fix(m.group(2), m.group(3)), b.group(2)) + b.group(3), text)


def entry_from(executable: str, *, entry_script: str = "", environ: dict | None = None) -> Entry:
    """The entry for this install, from facts the caller read: `entry_script` is the absolute path of an installed
    `pokepod` script when there is one, else the Python that runs it is used with `-m pokepod`."""
    environ = environ or {}
    run = shlex.quote(entry_script) if entry_script else f"{shlex.quote(executable)} -m pokepod"
    env = tuple((n, environ[n]) for n in ENV_NAMES if environ.get(n))
    return Entry(run=run, env=env)
