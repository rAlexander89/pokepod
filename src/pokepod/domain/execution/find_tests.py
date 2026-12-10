"""How to set up, test and start a repo, read from the files at its root. Pure.

It only ever answers with a command from the fixed list here: nothing written in the repo becomes part of the command.
A command a person typed in Settings always wins; this is for when they typed none.
"""

from __future__ import annotations

import json
import re
from typing import Callable, Iterable

UNSET = ("", "make test")  # nobody chose: empty, or the value every new config starts with
OFF = "none"  # typed in Settings: do not install, or do not start an app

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


# only what a lock file pins: an install never picks up a version nobody locked
_LOCKED = (("pnpm-lock.yaml", "pnpm install --frozen-lockfile"), ("yarn.lock", "yarn install --frozen-lockfile"),
           ("bun.lockb", "bun install --frozen-lockfile"), ("bun.lock", "bun install --frozen-lockfile"),
           ("package-lock.json", "npm ci"), ("npm-shrinkwrap.json", "npm ci"))


def install(names: Iterable[str]) -> str:
    """The command that fetches the repo's dependencies into a fresh checkout, or "" when its tools do that themselves
    (Go, Rust, Gradle, Maven, uv) or it cannot be told (plain pip)."""
    have = set(names)
    if "package.json" in have:
        if "yarn.lock" in have and ".yarnrc.yml" in have:  # Yarn 2 and later: the lockfile flag is --immutable there
            return "yarn install --immutable"
        return next((command for lock, command in _LOCKED if lock in have), "npm install --no-package-lock")
    for marker, command in (("poetry.lock", "poetry install"), ("Gemfile.lock", "bundle install"), ("mix.exs", "mix deps.get")):
        if marker in have:
            return command
    return ""


def app(names: Iterable[str], read: Callable[[str], str]) -> str:
    """The command that starts the repo's app on {port}, or "". The port is also given as the PORT variable."""
    have = set(names)
    if "package.json" in have:
        try:
            scripts = json.loads(read("package.json"))["scripts"]
            name = next(n for n in ("dev", "start") if isinstance(scripts.get(n), str) and scripts[n].strip())
        except (ValueError, KeyError, TypeError, AttributeError, StopIteration):
            return ""
        manager = next((m for lock, m in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lockb", "bun"),
                                          ("bun.lock", "bun")) if lock in have), "npm")
        words = set(re.split(r"[\s&|;]+", scripts[name]))
        flags = ""
        if words & {"vite", "astro", "nuxt", "nuxi", "ng"}:  # these listen on "localhost" only unless told an address
            flags = "--port {port} --host 127.0.0.1"
        elif "next" in words:
            flags = "--port {port}"
        if flags and manager == "npm":
            flags = "-- " + flags
        return " ".join(x for x in (manager, "run", name, flags) if x)
    if "manage.py" in have:
        runner = "uv run " if "uv.lock" in have else "poetry run " if "poetry.lock" in have else ""
        return f"{runner}python3 manage.py runserver 127.0.0.1:{{port}}"
    return ""
