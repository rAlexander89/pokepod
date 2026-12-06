"""Version ranges for manifests: "pokepod-plugin-api>=0.1,<0.2". Numeric parts only; comparisons are on tuples of ints."""

from __future__ import annotations

import re

_OP = re.compile(r"^(>=|<=|==|!=|>|<)\s*(\d+(?:\.\d+)*)$")


def parse(version: str) -> tuple[int, ...]:
    """'0.1' -> (0, 1). Raises ValueError for anything that is not dotted numbers."""
    if not re.fullmatch(r"\d+(?:\.\d+)*", version.strip()):
        raise ValueError(f"not a version: {version!r}")
    return tuple(int(part) for part in version.strip().split("."))


def satisfies(version: str, spec: str) -> bool:
    """True when `version` meets every comparator in `spec`, e.g. ">=0.1,<0.2"."""
    have = parse(version)
    for part in spec.split(","):
        match = _OP.match(part.strip())
        if not match:
            raise ValueError(f"bad version range: {spec!r}")
        op, want = match.group(1), parse(match.group(2))
        if not _compare(have, op, want):
            return False
    return True


def _compare(have: tuple[int, ...], op: str, want: tuple[int, ...]) -> bool:
    width = max(len(have), len(want))
    a = have + (0,) * (width - len(have))  # 0.1 == 0.1.0
    b = want + (0,) * (width - len(want))
    return {">=": a >= b, "<=": a <= b, "==": a == b, "!=": a != b, ">": a > b, "<": a < b}[op]
