"""The plugin API's public names and signatures match the committed snapshot.

A change here is deliberate: regenerate the snapshot with
    .venv/bin/python tests/contract/test_plugin_api_snapshot.py --write
and say in the commit what changed and why.
"""
import dataclasses
import inspect
import sys
from pathlib import Path

import pokepod.plugin_api as api

SNAPSHOT = Path(__file__).with_name("plugin_api_snapshot.txt")


def describe() -> str:
    lines = [f"API_VERSION {api.API_VERSION}"]
    for name in sorted(api.__all__):
        obj = getattr(api, name)
        if inspect.isclass(obj):
            kind = "protocol" if getattr(obj, "_is_protocol", False) else "class"
            lines.append(f"{kind} {name}")
            if dataclasses.is_dataclass(obj):
                for f in dataclasses.fields(obj):
                    default = "" if f.default is dataclasses.MISSING else " = " + repr(f.default)
                    lines.append(f"  field {f.name}: {f.type}{default}")
            for member, fn in sorted(vars(obj).items()):
                if member.startswith("_") or not callable(fn):
                    continue
                lines.append(f"  def {member}{inspect.signature(fn)}")
        elif inspect.ismodule(obj):  # by name and public functions: its repr holds this machine's own folder
            lines.append(f"module {name}")
            for member, fn in sorted(vars(obj).items()):
                if not member.startswith("_") and inspect.isfunction(fn) and fn.__module__ == obj.__name__:
                    lines.append(f"  def {member}{inspect.signature(fn)}")
        elif callable(obj):
            lines.append(f"def {name}{inspect.signature(obj)}")
        else:
            lines.append(f"const {name} = {obj!r}")
    return "\n".join(lines) + "\n"


def test_the_plugin_api_matches_its_snapshot():
    assert SNAPSHOT.exists(), "no snapshot yet: run this file with --write"
    assert describe() == SNAPSHOT.read_text(), "plugin API changed: regenerate the snapshot if the change is intended"


if __name__ == "__main__":
    if "--write" in sys.argv:
        SNAPSHOT.write_text(describe())
        print(f"wrote {SNAPSHOT}")
    else:
        print(describe(), end="")
