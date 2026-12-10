"""What `pokepod update` would do, written out before it does anything. Pure.

An update is only offered for an install it understands: a checkout of the repository that pip, pipx or uv installed from.
For those the steps are the same four things a person does by hand, in the same order, with the exact command for each:

  1. back up the database and the config,
  2. fetch the release tags and move the checkout to the one chosen,
  3. install the new code over the old, in the environment Pokepod runs in,
  4. apply the database steps, then run the checks.

The plan is data (a list of steps with their commands) so the terminal and the Settings page show the same thing, and so a
test can read it without running a shell.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass, field

EDITABLE, PIPX, UV_TOOL, UNSUPPORTED = "pip", "pipx", "uv", "unsupported"

KIND_WORDS = {
    EDITABLE: "a git checkout installed with pip (editable)",
    PIPX: "a git checkout installed with pipx",
    UV_TOOL: "a git checkout installed with uv tool",
    UNSUPPORTED: "an install this command cannot update",
}

CONFIRM_WORD = "update"


@dataclass(frozen=True)
class InstallInfo:
    kind: str = UNSUPPORTED
    root: str = ""  # the checkout the code comes from
    python: str = ""  # the interpreter Pokepod runs with
    editable: bool = True
    dirty: bool = False  # tracked files changed in the checkout
    ref: str = ""  # where the checkout is: a branch name, or a tag, or a short commit
    remote_ok: bool = True  # origin is the Pokepod repository
    why: str = ""  # when the kind is unsupported: what was found, in words
    uv: str = ""  # path to uv, when that is how it was installed


# step kinds
BACKUP, GIT, INSTALL, POKEPOD = "backup", "git", "install", "pokepod"


@dataclass(frozen=True)
class Step:
    kind: str
    label: str
    argv: tuple = ()  # what is run; empty for the backup, which is done in process
    fatal: bool = True  # when it fails the update has failed; the checks at the end only report

    @property
    def command(self) -> str:
        return shlex.join(self.argv) if self.argv else ""


@dataclass
class Plan:
    target: str = ""  # the release tag
    current: str = ""
    steps: list = field(default_factory=list)
    refusals: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.refusals


def _install_argv(info: InstallInfo) -> tuple:
    if info.kind == PIPX:
        return ("pipx", "install", "--force") + (("--editable",) if info.editable else ()) + (info.root,)
    if info.kind == UV_TOOL:
        return (info.uv or "uv", "tool", "install", "--force") + (("--editable",) if info.editable else ()) + (info.root,)
    return (info.python or "python", "-m", "pip", "install") + (("-e",) if info.editable else ()) + (info.root,)


def build(info: InstallInfo, *, target: str, current: str, force: bool = False) -> Plan:
    """The plan to move this install to the release tagged `target`."""
    plan = Plan(target=target, current=current)
    if info.kind == UNSUPPORTED:
        plan.refusals.append(f"This install cannot be updated by this command: {info.why or 'it is not a git checkout'}. "
                             "Install again from the repository (see the README), or pull and reinstall by hand.")
        return plan
    if info.dirty and not force:
        plan.refusals.append(f"{info.root} has changes that are not committed. Commit or stash them first, or run "
                             "`pokepod update --force` to move anyway (the changes stay in the files; a checkout that "
                             "would overwrite them is refused by git).")
    if not info.remote_ok:
        plan.notes.append("The checkout's origin is not github.com/rAlexander89/pokepod. Tags come from that origin.")
    plan.steps = [
        Step(BACKUP, "Back up the database and the config"),
        Step(GIT, "Fetch the release tags", ("git", "-C", info.root, "fetch", "--tags", "--force", "origin"), fatal=False),
        Step(GIT, f"Move the checkout to {target}", ("git", "-C", info.root, "checkout", "--detach", target)),
        Step(INSTALL, "Install the new code", _install_argv(info)),
        Step(POKEPOD, "Check which version is installed", ("pokepod", "--version"), fatal=False),
        Step(POKEPOD, "Apply the database steps", ("pokepod", "upgrade")),
        Step(POKEPOD, "Run the checks", ("pokepod", "doctor"), fatal=False),
    ]
    return plan


def lines(plan: Plan, info: InstallInfo) -> list[str]:
    """What the terminal prints before it asks."""
    out = [f"Update {plan.current or 'this install'} -> {plan.target}", f"Install: {KIND_WORDS.get(info.kind, info.kind)} at {info.root or '?'}"]
    out += [f"Note: {n}" for n in plan.notes]
    out += [f"Cannot go ahead: {r}" for r in plan.refusals]
    if plan.ok:
        out.append("It will:")
        for i, s in enumerate(plan.steps, 1):
            out.append(f"  {i}. {s.label}" + (f"\n       `{s.command}`" if s.argv else ""))
        out.append(f"Your repositories are not touched. Afterwards, restart Pokepod to run the new version.")
    return out


def rollback_lines(info: InstallInfo, *, previous: str, backup: str) -> list[str]:
    """How to go back, after a step failed or the new version is not wanted. Shown with the failure."""
    out = [f"To go back to {previous or 'where you were'}:"]
    if previous:
        out.append(f"  `git -C {shlex.quote(info.root)} checkout {shlex.quote(previous)}`")
        out.append(f"  `{shlex.join(_install_argv(info))}`")
    if backup:
        out.append(f"  `pokepod reinstall --restore {shlex.quote(backup)}`   (puts the database and config from before the update back)")
    return out
