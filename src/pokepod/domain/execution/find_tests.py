"""Which command runs a repo's tests, read from the files at its root. Pure.

It only ever answers with a command from the fixed list here: nothing written in the repo becomes part of the command.
A command a person typed in Settings always wins; this is for when they typed none.
"""

from __future__ import annotations

import json
import re
from typing import Callable, Iterable

UNSET = ("", "make test")  # nobody chose: empty, or the value every new config starts with

_NO_TEST_YET = "no test specified"  # what `npm init` puts in package.json until someone writes a real script


def find(names: Iterable[str], read: Callable[[str], str]) -> str:
    """The command for a repo with these root entries, or "" when none is recognised. `read` returns a root file's text,
    or "" when it cannot."""
    have = set(names)
    for makefile in ("GNUmakefile", "makefile", "Makefile"):
        if makefile in have and re.search(r"^test\s*:(?!=)", read(makefile), re.M):
            return "make test"
    if "package.json" in have and (command := _node(have, read("package.json"))):
        return command
    if _python(have, read):
        runner = "uv run pytest" if "uv.lock" in have else "poetry run pytest" if "poetry.lock" in have else ""
        return runner or "python3 -m pytest"
    for marker, command in (("go.mod", "go test ./..."), ("Cargo.toml", "cargo test"), ("mix.exs", "mix test"),
                            ("gradlew", "./gradlew test"), ("pom.xml", "mvn test")):
        if marker in have:
            return command
    if "Gemfile" in have and "spec" in have:
        return "bundle exec rspec"
    return ""


def _node(have: set, text: str) -> str:
    try:
        script = json.loads(text)["scripts"]["test"]
    except (ValueError, KeyError, TypeError):
        return ""
    if not isinstance(script, str) or not script.strip() or _NO_TEST_YET in script:
        return ""
    for lock, command in (("pnpm-lock.yaml", "pnpm test"), ("yarn.lock", "yarn test"),
                          ("bun.lockb", "bun run test"), ("bun.lock", "bun run test")):
        if lock in have:
            return command
    return "npm test"


def _python(have: set, read: Callable[[str], str]) -> bool:
    if have & {"pytest.ini", "conftest.py"}:
        return True
    if "pyproject.toml" in have and "pytest" in read("pyproject.toml"):
        return True
    if any(name in have and "pytest" in read(name) for name in ("tox.ini", "setup.cfg", "requirements.txt",
                                                               "requirements-dev.txt")):
        return True
    return "tests" in have and bool(have & {"pyproject.toml", "setup.py", "requirements.txt"})
