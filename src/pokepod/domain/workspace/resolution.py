"""When a setup step or a check fails: what Pokepod finds, what it thinks, and what it offers to do about it. Pure.

A failure is investigated (read-only), diagnosed in plain words with a stated confidence, and answered with one proposed
action. The action runs only when the person presses its button. This module holds the words and the rules every caller
keeps, so the wizard, `pokepod doctor`, the Apps page and a flag card cannot disagree:

- an action is one of four kinds: `run` (a command, shown exactly), `start` (a command that needs the person to do the next
  part, such as a browser sign-in), `setting` (a change to what is saved) or `person` / `operator` (nothing Pokepod can do:
  the exact instruction, who can do it, and a message to send);
- a command that could delete, push, merge, change a credential or use `sudo` needs its own, separate confirm;
- nothing here holds a value: text is redacted, and a secret is only ever a name.
"""

from __future__ import annotations

import hashlib
import re
import shlex
from dataclasses import dataclass, field

from pokepod.domain.shared.redaction import redact

_QUOTED = re.compile(r"`[^`]*`|\"[^\"]*\"|'[^']*'")
_NOISE = re.compile(r"[A-Z][A-Z0-9]+-\d+|(?:/[\w.@~-]+){2,}|\b\d+\b|\b[0-9a-f]{7,}\b", re.I)


def _normalise(text: str) -> str:
    """The failure's words with what changes from run to run taken out: quoted text, keys, paths, numbers (as fix memory does)."""
    t = _QUOTED.sub(" ", str(text or "").lower())
    return " ".join(re.sub(r"[^a-z\s]", " ", _NOISE.sub(" ", t)).split())



RUN, START, SETTING, PERSON, OPERATOR = "run", "start", "setting", "person", "operator"
ACTION_KINDS = (RUN, START, SETTING, PERSON, OPERATOR)
RUNNABLE = (RUN, START, SETTING)  # the kinds that get a "Run this fix" button
SURE, LIKELY, GUESS = "sure", "likely", "guess"
CONFIDENCE = (SURE, LIKELY, GUESS)
CONFIDENCE_WORDS = {SURE: "Pokepod is sure of this: it read it directly.",
                    LIKELY: "Pokepod thinks this is likely, from what it found.",
                    GUESS: "This is a guess. Pokepod could not confirm it."}
OPEN, RESOLVED, SKIPPED = "open", "resolved", "skipped"
MAX_TEXT = 600
MAX_OUTPUT = 4000


@dataclass(frozen=True)
class Failure:
    """One thing that failed. `check` is a registry entry, `kind` one of that entry's failure kinds, `subject` what it is
    about (an app, a repo, a step) and `text` what the check said, redacted."""
    check: str
    kind: str
    text: str = ""
    subject: str = ""

    def __post_init__(self):
        object.__setattr__(self, "text", clip(redact(self.text), MAX_TEXT))

    @property
    def key(self) -> str:
        """The same failure coming back: same check, kind and subject, with what changes from run to run taken out."""
        return hashlib.sha1(f"{self.check}|{self.kind}|{self.subject}|{_normalise(self.text)}".encode()).hexdigest()[:16]

    @property
    def id(self) -> str:
        return f"{self.check}-{self.key}"


@dataclass(frozen=True)
class Diagnosis:
    summary: str  # what failed, in one plain sentence
    cause: str  # the most likely cause
    why: str  # why Pokepod thinks so
    confidence: str = LIKELY
    evidence: tuple[str, ...] = ()  # what it read, redacted

    def __post_init__(self):
        if self.confidence not in CONFIDENCE:
            raise ValueError(f"confidence must be one of {', '.join(CONFIDENCE)}")
        object.__setattr__(self, "evidence", tuple(clip(redact(e), 240) for e in self.evidence))

    @property
    def says(self) -> str:
        return CONFIDENCE_WORDS[self.confidence]


@dataclass(frozen=True)
class Action:
    """What Pokepod would do, or what the person must. `command` is the exact command as shown; `argv` is what runs."""
    kind: str
    label: str  # the button, or the heading of the instruction
    argv: tuple[str, ...] = ()
    setting: tuple[tuple[str, str], ...] = ()  # (name, new value) of a saved setting a `setting` action changes
    touches: str = ""  # who and what it touches, said before it runs
    steps: tuple[str, ...] = ()  # for `start`, `person` and `operator`: what the person does
    who: str = ""  # for `person` and `operator`: who can do it
    request: str = ""  # for `operator`: a message the person can send them
    link: str = ""  # a page where the person does it
    confirm: str = ""  # a separate, specific confirm this action needs before it runs

    def __post_init__(self):
        if self.kind not in ACTION_KINDS:
            raise ValueError(f"an action is one of {', '.join(ACTION_KINDS)}")
        if self.kind in (RUN, START) and not self.argv:
            raise ValueError("a command action needs its command")
        if self.kind == SETTING and not self.setting:
            raise ValueError("a setting action needs what it changes")
        if self.kind in (PERSON, OPERATOR, START) and not self.steps:
            raise ValueError("an action for a person says what they do")
        if self.kind == OPERATOR and not (self.who and self.request):
            raise ValueError("an operator action says who can do it and what to ask")

    @property
    def command(self) -> str:
        if self.argv:
            return shlex.join(self.argv)
        return "; ".join(f"{k} = {v}" for k, v in self.setting)

    @property
    def runnable(self) -> bool:
        return self.kind in RUNNABLE

    @property
    def id(self) -> str:
        """Which fix this is, so the same one is never offered twice for a failure."""
        return hashlib.sha1(f"{self.kind}|{self.command}|{'/'.join(self.steps)}|{self.label}".encode()).hexdigest()[:12]

    @property
    def risk(self) -> str:
        """Why this needs its own confirm: its own words, or what the command would do."""
        return self.confirm or danger(self.argv)


@dataclass(frozen=True)
class Candidate:
    diagnosis: Diagnosis
    action: Action


@dataclass
class Tried:
    action_id: str
    label: str
    command: str
    outcome: str  # "fixed", "still failing", "could not run"
    output: str = ""
    at: int = 0


@dataclass
class Proposal:
    """What is on the page: the diagnosis, the action, what was tried, and what the person said."""
    failure: Failure
    diagnosis: Diagnosis
    action: Action
    tried: list[Tried] = field(default_factory=list)
    suggestion: str = ""
    known: str = ""  # "This worked the last time", when memory says so
    status: str = OPEN
    source: str = "rules"  # "rules", "memory", or "investigator"


def clip(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def output_of(text: str, extra=()) -> str:
    """What a command printed: redacted, and the end of it (the part that says what went wrong)."""
    clean = redact(str(text or ""), extra).strip()
    return clean if len(clean) <= MAX_OUTPUT else "…" + clean[-(MAX_OUTPUT - 1):]


# --- what a command may do ---------------------------------------------------------------------------------------------

_ALWAYS = {"sudo": "It runs with sudo, as an administrator.", "su": "It switches to another user.",
           "doas": "It runs as an administrator.", "curl": "It sends or fetches over the network.",
           "wget": "It fetches over the network.", "ssh": "It connects to another machine.", "scp": "It copies to another machine.",
           "dd": "It writes raw to a disk.", "mkfs": "It formats a disk.", "chmod": "It changes who can read or write files.",
           "chown": "It changes who owns files."}
_DELETES = {"rm", "rmdir", "unlink", "shred", "trash"}
_GIT_DANGER = {"push": "It pushes to a remote.", "merge": "It merges branches.", "rebase": "It rewrites history.",
               "reset": "It discards work.", "clean": "It deletes untracked files.", "checkout": "It can discard changes.",
               "restore": "It can discard changes.", "branch": "It can delete a branch.", "tag": "It publishes or changes tags.",
               "stash": "It moves your uncommitted work.", "gc": "It rewrites the repository's store."}
_CREDENTIAL_WORDS = re.compile(r"(?:^|[ =/_.-])(?:credentials?|password|passwd|secrets?|token|api[_-]?key|keychain|login|logout|"
                               r"auth|configure|sso)(?:$|[ =/_.-])", re.I)
_SAFE_LOGIN = {("aws", "sso", "login"), ("gh", "auth", "login"), ("claude", "auth", "login"), ("docker", "login")}


def danger(argv) -> str:
    """Why a command needs its own, separate confirm, or "" when it does not. Deleting files, pushing, merging, `sudo` and
    anything that changes a credential are never run on the press of the fix button alone. A login the person completes
    themselves (`aws sso login`) is not a change of credential by Pokepod: it opens their own sign-in."""
    argv = tuple(str(a) for a in argv or ())
    if not argv:
        return ""
    name = argv[0].rsplit("/", 1)[-1]
    if name in _ALWAYS:
        return _ALWAYS[name]
    if name in _DELETES or (name == "find" and ("-delete" in argv or "-exec" in argv)):
        return "It deletes files."
    if name == "git" and len(argv) > 1:
        sub = next((a for a in argv[1:] if not a.startswith("-")), "")
        if sub in _GIT_DANGER:
            return _GIT_DANGER[sub]
    if name in ("gh",) and len(argv) > 2 and argv[1] in ("pr", "release", "repo") and argv[2] in ("merge", "create", "delete", "edit"):
        return "It changes something on GitHub."
    if tuple(argv[:3]) in _SAFE_LOGIN or tuple(argv[:2]) in _SAFE_LOGIN:
        return ""
    if name in ("npm", "pnpm", "yarn") and any(a in ("publish", "unpublish", "login", "logout", "adduser", "token") for a in argv[1:]):
        return "It publishes or changes a registry login."
    if name == "aws" and any(a in ("configure", "set") for a in argv[1:3]):
        return "It changes the saved AWS credentials."
    if name in ("sh", "bash", "zsh", "eval", "xargs"):
        return "It runs another command that Pokepod cannot show in full."
    if any(_CREDENTIAL_WORDS.search(a) for a in argv[1:2]) and name not in ("pokepod",):
        return "It touches a credential."
    return ""


def never(argv) -> bool:
    """A command no fix button runs, even with a confirm: it would need the person at a keyboard in a shell of their own."""
    argv = tuple(str(a) for a in argv or ())
    return bool(argv) and argv[0].rsplit("/", 1)[-1] in ("sudo", "su", "doas", "dd", "mkfs", "curl", "wget", "ssh", "scp")


# --- picking and recording ---------------------------------------------------------------------------------------------

def unused(candidates: list[Candidate], tried: list[Tried]) -> list[Candidate]:
    """The candidates not tried yet, in order: the same fix is never proposed twice."""
    done = {t.action_id for t in tried}
    return [c for c in candidates if c.action.id not in done]


def nothing_left(failure: Failure, tried: list[Tried], suggestion: str = "") -> Candidate:
    """When every fix Pokepod can offer has been tried: say so, and what the person can do."""
    said = "; ".join(f"{t.label} ({t.outcome})" for t in tried) or "nothing yet"
    return Candidate(
        Diagnosis(f"{failure.text or 'The check'} is still failing.",
                  "Nothing Pokepod can do by itself is left.", f"It already tried: {said}.", GUESS, ()),
        Action(PERSON, "This one needs you", steps=(
            "Read the last output above: it is the newest evidence.",
            "Use \"Suggest a different way\" to tell Pokepod what to try, or fix it yourself and press Check again.",
            "If it cannot be fixed, press Skip for now: the step stays on the list."), who="you"))


def from_suggestion(failure: Failure, text: str, tried: list[Tried]) -> Candidate:
    """What Pokepod can say with no investigator to take the person's idea into account: it shows the idea back, as a thing for
    the person to do, and does not pretend to have planned around it."""
    said = clip(redact(text), MAX_TEXT)
    return Candidate(
        Diagnosis(f"You suggested: {said}", "Pokepod could not turn this into a command it can run for you by itself.",
                  "No agent looked into it (Claude Code access or the resolver agent is off, or it found nothing), so nothing new was worked out.", GUESS, ()),
        Action(PERSON, "Try your idea", steps=(f"Do this: {said}", "Then press Check again."), who="you"))


# --- keeping and reading back -----------------------------------------------------------------------------------------

def candidate_dict(c: Candidate) -> dict:
    d, a = c.diagnosis, c.action
    return {"diagnosis": {"summary": d.summary, "cause": d.cause, "why": d.why, "confidence": d.confidence, "evidence": list(d.evidence)},
            "action": {"kind": a.kind, "label": a.label, "argv": list(a.argv), "setting": [list(p) for p in a.setting],
                       "touches": a.touches, "steps": list(a.steps), "who": a.who, "request": a.request, "link": a.link,
                       "confirm": a.confirm}}


def candidate_from(d: dict) -> Candidate | None:
    """The candidate kept in a row, or None when it cannot be read (a row from an older version): it is then made again."""
    try:
        g, a = d["diagnosis"], d["action"]
        return Candidate(
            Diagnosis(str(g["summary"]), str(g["cause"]), str(g["why"]), g.get("confidence", GUESS), tuple(g.get("evidence", ()))),
            Action(a["kind"], str(a["label"]), tuple(a.get("argv", ())), tuple((str(k), str(v)) for k, v in a.get("setting", ())),
                   str(a.get("touches", "")), tuple(a.get("steps", ())), str(a.get("who", "")), str(a.get("request", "")),
                   str(a.get("link", "")), str(a.get("confirm", ""))))
    except (KeyError, TypeError, ValueError):
        return None


def candidate_checked(raw: dict) -> Candidate:
    """A candidate an investigator proposed, checked: its words redacted, its command not one that never runs, and a command
    only for kinds that run. Raises ValueError saying what is wrong, so the investigator can be told."""
    c = candidate_from(raw)
    if c is None:
        raise ValueError("a proposal needs a diagnosis (summary, cause, why, confidence) and an action (kind, label, and its command or steps)")
    if c.action.kind in (RUN, START) and never(c.action.argv):
        raise ValueError(f"`{c.action.argv[0]}` is never run as a fix: give the person the instruction instead")
    return c
