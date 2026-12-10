"""Which Node version a repo asks for, and whether the one on this machine is it. Pure.

A repo says it in `.nvmrc`, `.node-version`, `.tool-versions`, `volta.node` or `engines.node` in package.json. The first
that names a version wins; the app's own folder is read before the repo root. The version Pokepod finds when it runs `node
--version` is what every app it starts runs on, so a repo that wants Node 22 on a machine whose shell has Node 18 fails with
errors that look like anything but a version problem (`Cannot find module`, a syntax error, an engine warning). Only a spec
that can be read exactly is compared; `lts/*`, `latest` and anything odd answer "cannot tell", never "wrong".
"""

from __future__ import annotations

import json
import re
from typing import Callable

_FILES = (".nvmrc", ".node-version", ".tool-versions")
_VERSION = re.compile(r"^v?(\d+)(?:\.(\d+|x|\*))?(?:\.(\d+|x|\*))?(?:[-+][\w.-]+)?$", re.I)
_CLAUSE = re.compile(r"(>=|<=|>|<|=|\^|~)?\s*v?(\d+(?:\.(?:\d+|x|\*))*(?:\.(?:\d+|x|\*))?)", re.I)


def wanted(root: str, read: Callable[[str], str]) -> dict | None:
    """{spec, source} for the first file that names a version, looking in the app's folder then the repo root."""
    for base in dict.fromkeys([root.strip("/"), ""]):
        prefix = f"{base}/" if base else ""
        for name in _FILES:
            text = read(prefix + name) or ""
            spec = _from_file(name, text)
            if spec:
                return {"spec": spec, "source": prefix + name}
        spec = _from_package(read(prefix + "package.json") or "")
        if spec:
            return {"spec": spec[0], "source": f"{prefix}package.json ({spec[1]})"}
    return None


def _from_file(name: str, text: str) -> str:
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if name == ".tool-versions":
            parts = line.split()
            if len(parts) >= 2 and parts[0] in ("nodejs", "node"):
                return parts[1]
            continue
        return line  # .nvmrc and .node-version: the first line
    return ""


def _from_package(text: str) -> tuple[str, str] | None:
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    volta = data.get("volta")
    if isinstance(volta, dict) and isinstance(volta.get("node"), str) and volta["node"].strip():
        return volta["node"].strip(), "volta.node"
    engines = data.get("engines")
    if isinstance(engines, dict) and isinstance(engines.get("node"), str) and engines["node"].strip():
        return engines["node"].strip(), "engines.node"
    return None


def parse_actual(text: str) -> tuple[int, int, int] | None:
    """`v20.11.1` as (20, 11, 1), or None when it is not a version."""
    m = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def satisfies(actual: tuple[int, int, int], spec: str) -> bool | None:
    """Does this version meet the spec? None when the spec cannot be read exactly (an alias such as `lts/*`)."""
    spec = (spec or "").strip()
    if not spec or re.search(r"[a-z]{2,}", re.sub(r"\.x\b", "", spec, flags=re.I)):  # lts/*, latest, node, stable
        return None
    results = []
    for alternative in re.split(r"\s*\|\|\s*", spec):
        verdict = _all(actual, alternative)
        if verdict is None:
            return None
        results.append(verdict)
    return any(results)


def _all(actual: tuple[int, int, int], text: str) -> bool | None:
    text = re.sub(r"(>=|<=|>|<|=|\^|~)\s+", r"\1", text.strip())
    parts = re.sub(r"\s+-\s+", " - ", text)
    if " - " in parts:  # a hyphen range: 18 - 20
        low, _, high = parts.partition(" - ")
        a, b = _bounds(low), _bounds(high)
        if a is None or b is None:
            return None
        return a[0] <= actual < b[1]
    verdict = True
    seen = False
    for token in text.split():
        m = _CLAUSE.fullmatch(token)
        if not m:
            return None
        seen = True
        op, version = m.group(1) or "", m.group(2)
        bounds = _bounds(version)
        if bounds is None:
            return None
        low, high = bounds
        if op in ("", "="):
            ok = low <= actual < high
        elif op == ">=":
            ok = actual >= low
        elif op == ">":
            ok = actual >= high
        elif op == "<":
            ok = actual < low
        elif op == "<=":
            ok = actual < high
        elif op == "^":
            ok = low <= actual < _caret(low, version)
        else:  # ~
            ok = low <= actual < _tilde(low, version)
        verdict = verdict and ok
    return verdict if seen else None


def _bounds(version: str):
    """[low, high) of the versions a partial version names: `20` is 20.0.0 up to 21.0.0, `20.11` up to 20.12.0."""
    m = _VERSION.match(version.strip())
    if not m:
        return None
    parts = [m.group(1), m.group(2), m.group(3)]
    nums: list[int] = []
    for p in parts:
        if p is None or p in ("x", "X", "*"):
            break
        nums.append(int(p))
    low = tuple(nums + [0] * (3 - len(nums)))
    high = list(low)
    index = len(nums) - 1
    high[index] += 1
    for i in range(index + 1, 3):
        high[i] = 0
    return low, tuple(high)


def _caret(low: tuple, version: str) -> tuple:
    given = len([p for p in version.split(".") if p not in ("x", "X", "*")])
    if low[0] > 0 or given <= 1:
        return (low[0] + 1, 0, 0)
    if low[1] > 0 or given == 2:
        return (0, low[1] + 1, 0)
    return (0, 0, low[2] + 1)


def _tilde(low: tuple, version: str) -> tuple:
    given = len([p for p in version.split(".") if p not in ("x", "X", "*")])
    return (low[0] + 1, 0, 0) if given <= 1 else (low[0], low[1] + 1, 0)
