"""What a repo's own instructions say about running an app. Pure.

A README that says "`pnpm run dev` binds the dev stage" or "`pnpm start` ... most of the app will not function" is better
evidence than a ranking of script names. This reads such text and returns facts about the scripts and make targets that
exist: which one the docs name as the way to run, which one they say does not work on its own (with the sentence), and what
running it takes (a cloud login, Docker or a container, environment variables by name). Nothing in the text becomes a
command: the caller matches what was found against scripts that exist and builds the command in its own fixed shape.
"""

from __future__ import annotations

import re
from typing import Callable

DOC_FILES = ("README.md", "readme.md", "README")
REPO_DOCS = ("README.md", "AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md")
MAX_DOCS_FILES = 6  # of a docs folder
# A file in a docs folder counts as run instructions only when its name says it is about running or setting up the project:
# `docs/development.md`, `docs/local-setup.md`, `docs/getting-started.md`. Architecture notes, plans, TODO lists and write-ups
# of bugs talk about AWS, Docker and variables without the app needing any of them.
_RUN_DOC_WORDS = {"dev", "develop", "development", "local", "locally", "setup", "install", "installation", "quickstart", "getting",
                  "started", "start", "running", "onboarding", "contributing", "readme", "usage", "environment", "prerequisites",
                  "requirements"}


def is_run_doc(name: str) -> bool:
    """True for a docs-folder file whose name says it is about running or setting up the project."""
    return bool(set(re.split(r"[^a-z0-9]+", name.lower().removesuffix(".md"))) & _RUN_DOC_WORDS)
MAX_TEXT = 60_000
SCRIPT_KEYS = ("dev", "start", "serve", "run")
TOOL_KEYS = ("uvicorn", "flask", "gunicorn", "bin/dev", "rails", "go", "air", "foreman", "honcho")  # how a non-Node app is run
_SCRIPT_WORDS = r"(dev|start|serve|run)"
_RUN = re.compile(
    rf"\b(?:pnpm|npm|yarn|bun)\s+(?:--filter\s+\S+\s+|-F\s+\S+\s+|workspace\s+\S+\s+)?(?:run\s+)?(dev|start|serve)\b"
    r"|\bmake\s+(dev|run|serve|start)\b", re.I)
_TOOLS = (("uvicorn", re.compile(r"\buvicorn\s+[\w.]+:\w+|\bpython3?\s+-m\s+uvicorn\b")),
          ("flask", re.compile(r"\bflask\s+(?:--app\s+\S+\s+)?run\b|\bpython3?\s+-m\s+flask\b")),
          ("gunicorn", re.compile(r"\bgunicorn\s+[\w.]+:\w+")),
          ("bin/dev", re.compile(r"(?:^|[\s`])(?:\./)?bin/dev\b")),
          ("rails", re.compile(r"\b(?:bin/)?rails\s+(?:s|server)\b")),
          ("go", re.compile(r"\bgo\s+run\s+\S+")),
          ("air", re.compile(r"(?:^|[\s`$])air(?:\s*$|\s*`|\s+-)")),
          ("foreman", re.compile(r"\bforeman\s+start\b|\bheroku\s+local\b")),
          ("honcho", re.compile(r"\bhoncho\s+start\b")))
_COMMAND_START = ("pnpm", "npm", "yarn", "bun", "make", "uvicorn", "flask", "gunicorn", "bin/", "./bin/", "rails", "go ", "air",
                  "foreman", "honcho", "heroku", "python", "poetry", "uv ", "bundle", "PORT=")
_STEP_SCRIPT = re.compile(r"\b(?:pnpm|npm|yarn|bun)\s+(?:--filter\s+\S+\s+|-F\s+\S+\s+|workspace\s+\S+\s+)?(?:run\s+)?([\w][\w:.-]*)"
                          r"|\bmake\s+([\w-]+)|\b(?:bin/)?rails\s+(db:[\w:]+)", re.I)
_SEED = re.compile(r"\bseed(?:s|ed|ing)?\b", re.I)
_MIGRATE = re.compile(r"\bmigrat(?:e|es|ed|ion|ions)\b", re.I)
_BUILD = re.compile(r"\bbuild\b", re.I)
# A seed or migrate step is a sentence that tells the reader to do it: a verb (run, apply, seed, migrate) or a command in code
# quotes. "Migrations: can never leave it half-migrated" and "the random seed is fixed" only mention the words.
_DO_STEP = re.compile(r"\b(?:run|runs|apply|applies|execute|perform)\b|(?<!random )\bseeds?\b(?!\s+(?:data|value|is|are)\b)|\bmigrates?\b"
                      r"|`[^`]*(?:seed|migrat|db:)[^`]*`", re.I)
_BEFORE = re.compile(r"\b(?:first|before|prior|beforehand)\b|must be built|needs? to be built", re.I)
MAX_STEPS = 12
_BROKEN = re.compile(r"will not (?:function|work)|won'?t (?:function|work)|does(?: not|n'?t) (?:function|work)|"
                     r"not (?:work|function) on its own|without [\w ]*(?:bindings|credentials|aws|sst)|most of the app", re.I)
_RUNS_IT = re.compile(r"\b(?:run|runs|start|starts|use|uses|binds?|launch(?:es)?|boot)\b", re.I)
_AWS = re.compile(r"\bAWS(?:[ _]credentials|_PROFILE| SSO| profile)|aws sso login|\bsst bind\b|binds? the `?\w+`? stage", re.I)
# Docker is a prerequisite when a document says so: Docker itself, a named service's container or image, or containers that must
# be running. The bare word "container" (a dependency-injection container, "the container asks for use cases") is not.
_DOCKER = re.compile(r"\bdocker(?:[ -]compose)?\b|\b(?:postgres|mysql|redis|mongo|localstack|dynamodb|minio)\w*\s+(?:container|image)s?\b"
                     r"|\bcontainers?\b.{0,30}\b(?:running|started)\b", re.I)
_VAR = re.compile(r"\b([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)\b")
_SKIP_VARS = {"NODE_ENV", "AWS_PROFILE", "LOCAL_DB", "TEST_MODE", "CI_ENV"}
_CONTAINERS = ("postgres", "mysql", "redis", "mongo", "localstack", "dynamodb", "minio")


def sentences(text: str) -> list[tuple[int, str]]:
    """[(line number, sentence)]: lines split into sentences, code fences and list bullets kept as they are."""
    out: list[tuple[int, str]] = []
    for n, line in enumerate(text[:MAX_TEXT].splitlines(), 1):
        line = re.sub(r"^\s*(?:[-*>]|\d+\.)\s+", "", line.strip())
        for part in re.split(r"(?<=[.!?:])\s+(?=[A-Z`])", line):
            part = part.strip()
            if part:
                out.append((n, part))
    return out


def scripts_in(sentence: str) -> list[str]:
    """The script names (`dev`, `start`, ...) a sentence names as a run command, and the tools (`uvicorn`, `bin/dev`, `go`...)
    that run an app that is not a Node package."""
    found = [next(g for g in m.groups() if g).lower() for m in _RUN.finditer(sentence)]
    return found + [key for key, pattern in _TOOLS if pattern.search(sentence)]


def scan(texts: list[tuple[str, str]]) -> dict:
    """What the documents say, from the first (the app's own) to the last. `texts` is [(path, text)].

    {named: {script: {source, sentence}}, broken: {script: {source, sentence}}, aws: {source, sentence}|None,
     docker: ..., containers: [names], variables: [names]}"""
    named: dict[str, dict] = {}
    broken: dict[str, dict] = {}
    aws = docker = None
    steps: list[dict] = []
    containers: list[str] = []
    variables: list[str] = []
    for path, text in texts:
        in_env = 0
        for n, sentence in sentences(text):
            found = scripts_in(sentence)
            if found:
                if _BROKEN.search(sentence):
                    for s in found:
                        if s not in named:  # the document nearest the app is believed first
                            broken.setdefault(s, {"source": path, "sentence": _clip(sentence)})
                elif _RUNS_IT.search(sentence) or sentence.startswith(_COMMAND_START):
                    for s in found:
                        if s not in broken:
                            named.setdefault(s, {"source": path, "sentence": _clip(sentence)})
            if len(steps) < MAX_STEPS and not _BROKEN.search(sentence):
                steps += _steps_in(sentence, path)
            if aws is None and _AWS.search(sentence):
                aws = {"source": path, "sentence": _clip(sentence)}
            if _DOCKER.search(sentence):
                docker = docker or {"source": path, "sentence": _clip(sentence)}
                containers += [c for c in _CONTAINERS if re.search(rf"\b{c}\b", sentence, re.I)]
            if re.search(r"\.env(?:\.local)?\b|environment variables?|env vars?", sentence, re.I):
                in_env = 14
            if in_env:
                variables += [v for v in _VAR.findall(sentence) if v not in _SKIP_VARS and not v.startswith("AWS_")]
                in_env -= 1
    return {"named": named, "broken": broken, "aws": aws, "docker": docker,
            "containers": list(dict.fromkeys(containers)), "variables": list(dict.fromkeys(variables))[:20], "steps": steps}


def _steps_in(sentence: str, path: str) -> list[dict]:
    """The steps a sentence says come before the app runs: build ("run the build first"), seed ("seed the database") and
    migrate. {kind, script, sentence, source}; `script` is the name it gives (`db:seed`) or "". Only a record of what the
    text says: nothing here is a command."""
    do = _DO_STEP.search(sentence)
    kinds = [k for k, hit in (("seed", _SEED.search(sentence) and do), ("migrate", _MIGRATE.search(sentence) and do),
                              ("build", _BUILD.search(sentence) and _BEFORE.search(sentence))) if hit]
    m = _STEP_SCRIPT.search(sentence)
    script = next((g for g in m.groups() if g), "") if m else ""
    return [{"kind": k, "script": script, "sentence": _clip(sentence), "source": path} for k in kinds]


def _clip(sentence: str) -> str:
    return re.sub(r"\s+", " ", sentence).strip()[:300]


def gather(root: str, read: Callable[[str], str], listdir: Callable[[str], list[str]]) -> list[tuple[str, str]]:
    """The documents that may say how to run the app in `root` ("" is the repo root), the app's own first, then the repo's."""
    paths: list[str] = []
    if root:
        paths += [f"{root}/{n}" for n in DOC_FILES]
    paths += list(REPO_DOCS)
    try:
        paths += [f"docs/{n}" for n in sorted(listdir("docs"), key=str.lower)
                  if n.lower().endswith(".md") and is_run_doc(n)][:MAX_DOCS_FILES]
    except Exception:
        pass
    out = []
    for p in dict.fromkeys(paths):
        text = read(p)
        if text:
            out.append((p, text))
    return out
