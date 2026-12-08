"""What a browser check may be asked to do, as pure rules: viewports, targets, and the few steps a flow may take.

A target is a page path with optional steps. Steps are browser actions, never code: each has a known `action` and only
its own fields, so nothing an agent or a person writes here can run a script or a shell command. Targets always start at a
path of the app under test; no step can name another site.

A person writes one target a line:  /search | fill #q = flats | press Enter | wait_for .results | screenshot results
"""

from __future__ import annotations

import fnmatch
import re

NOTE = "browser_check"  # the ticket history note a check leaves: its id, run folder, verdict and targets

# name -> (width, height, phone-like)
VIEWPORTS: dict[str, tuple[int, int, bool]] = {
    "desktop": (1280, 800, False),
    "tablet": (768, 1024, False),
    "mobile": (375, 812, True),
    "narrow": (320, 640, True),
}

MAX_TARGETS = 8
MAX_STEPS = 15
MAX_SHOTS = 6  # screenshots one target may take
MAX_PATH = 500
MAX_SELECTOR = 300
MAX_VALUE = 500
FIELDS = {"goto": ("path",), "click": ("selector",), "fill": ("selector", "value"), "press": ("key",),
          "wait_for": ("selector",), "screenshot": ()}
OPTIONAL = {"press": ("selector",), "screenshot": ("name",)}
_KEY = re.compile(r"[A-Za-z0-9+_-]{1,40}")
_SHOT = re.compile(r"[a-z0-9][a-z0-9_-]{0,30}")

FRONT_END = ("*.html", "*.htm", "*.css", "*.scss", "*.sass", "*.less", "*.js", "*.mjs", "*.jsx", "*.ts", "*.tsx", "*.vue",
             "*.svelte", "*.astro", "*.jinja", "*.jinja2", "*.j2", "*.erb", "*.hbs", "*.templ", "*.svg")


class BadTarget(ValueError):
    pass


def touches_front_end(files, extra_globs=()) -> bool:
    """True when a changed file looks like front end: by its extension, or by one of the repo's own globs."""
    globs = (*FRONT_END, *[str(g) for g in extra_globs if str(g).strip()])
    return any(fnmatch.fnmatch(f, g) or fnmatch.fnmatch(f.rsplit("/", 1)[-1], g) for f in files for g in globs)


def viewports(names) -> list[str]:
    if names is None or names == []:
        return list(VIEWPORTS)
    if not isinstance(names, (list, tuple)):
        raise BadTarget("viewports is a list of names")
    unknown = [n for n in names if n not in VIEWPORTS]
    if unknown:
        raise BadTarget(f"unknown viewport(s) {unknown}; choose from {list(VIEWPORTS)}")
    return [n for n in VIEWPORTS if n in names]


def path(value) -> str:
    """A path on the app under test. Anything that could name another site is refused."""
    if not isinstance(value, str) or not value.strip():
        raise BadTarget("a target needs a path such as /search")
    text = value.strip()
    if not text.startswith("/"):
        text = "/" + text
    if text.startswith("//") or "\\" in text or "|" in text or len(text) > MAX_PATH or any(c <= " " for c in text):
        raise BadTarget(f"{value!r} is not a path on the app: start with one /, no spaces, backslashes or |")
    return text


def _text(step: dict, name: str, limit: int) -> str:
    value = step.get(name)
    if not isinstance(value, str) or (name != "value" and not value.strip()):
        raise BadTarget(f"{step['action']} needs {name}")
    if len(value) > limit or "|" in value or any(c in value for c in "\r\n\0"):
        raise BadTarget(f"the {name} of {step['action']} is too long, or has | or a line break")
    if name == "selector" and " = " in value:
        raise BadTarget("a selector cannot contain ' = '")
    return value if name == "value" else value.strip()


def step(raw) -> dict:
    if not isinstance(raw, dict) or raw.get("action") not in FIELDS:
        raise BadTarget(f"each step needs an action, one of {', '.join(FIELDS)}")
    action = raw["action"]
    allowed = ("action", *FIELDS[action], *OPTIONAL.get(action, ()))
    extra = sorted(str(k) for k in raw if k not in allowed)
    if extra:
        raise BadTarget(f"{action} does not take {', '.join(extra)}")
    out = {"action": action}
    for name in (*FIELDS[action], *OPTIONAL.get(action, ())):
        if name in OPTIONAL.get(action, ()) and not raw.get(name):
            continue
        if name == "path":
            out[name] = path(raw.get(name))
        elif name == "selector":
            out[name] = _text(raw, name, MAX_SELECTOR)
        elif name == "value":
            out[name] = _text(raw, name, MAX_VALUE)
        elif name == "key":
            if not isinstance(raw.get(name), str) or not _KEY.fullmatch(raw[name]):
                raise BadTarget("press needs a key such as Enter or Control+a")
            out[name] = raw[name]
        else:
            if not isinstance(raw[name], str) or not _SHOT.fullmatch(raw[name]):
                raise BadTarget("a screenshot's name is lower case letters, digits, - or _")
            out[name] = raw[name]
    return out


def target(raw) -> dict:
    """One target as {"path": ..., "steps": [...]}. A bare string is a path."""
    if isinstance(raw, str):
        raw = {"path": raw}
    if not isinstance(raw, dict) or sorted(str(k) for k in raw if k not in ("path", "steps")):
        raise BadTarget("a target is a path, or {path, steps}")
    steps = raw.get("steps") or []
    if not isinstance(steps, list) or len(steps) > MAX_STEPS:
        raise BadTarget(f"steps is a list of at most {MAX_STEPS}")
    clean = [step(s) for s in steps]
    shots = [s.get("name") for s in clean if s["action"] == "screenshot"]
    named = [n for n in shots if n]
    if len(shots) >= MAX_SHOTS or len(set(named)) != len(named):
        raise BadTarget(f"a target takes fewer than {MAX_SHOTS} screenshot steps, each with its own name")
    return {"path": path(raw.get("path")), "steps": clean}


def targets(raw) -> list[dict]:
    if not isinstance(raw, list) or not raw:
        raise BadTarget("targets is a list of page paths or flows, at least one")
    out: list[dict] = []
    for item in raw:
        one = target(item)
        if one not in out:
            out.append(one)
    if len(out) > MAX_TARGETS:
        raise BadTarget(f"at most {MAX_TARGETS} targets")
    return out


def step_line(s: dict) -> str:
    action = s["action"]
    if action == "fill":
        return f"fill {s['selector']} = {s['value']}"
    if action == "press":
        return f"press {s['key']}" + (f" {s['selector']}" if s.get("selector") else "")
    rest = s.get("path") or s.get("selector") or s.get("name") or ""
    return f"{action} {rest}".strip()


def target_line(t: dict) -> str:
    return " | ".join([t["path"], *[step_line(s) for s in t["steps"]]])


def parse_lines(text: str) -> list[dict]:
    """What a person typed, one target a line. An empty text is no targets."""
    found = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        first, *rest = [p.strip() for p in line.split("|")]
        steps = []
        for part in rest:
            action, _, arg = part.partition(" ")
            raw: dict = {"action": action}
            if action == "fill":
                selector, equals, value = arg.partition(" = ")
                if not equals:
                    raise BadTarget("write fill as: fill <selector> = <text>")
                raw |= {"selector": selector, "value": value}
            elif action == "press":
                key, _, selector = arg.partition(" ")
                raw |= {"key": key, "selector": selector}
            elif action == "goto":
                raw["path"] = arg
            elif action == "screenshot":
                raw["name"] = arg
            else:
                raw["selector"] = arg
            steps.append(raw)
        found.append({"path": first, "steps": steps})
    return targets(found) if found else []
