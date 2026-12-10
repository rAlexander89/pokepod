"""Build what an app imports before the app starts.

A workspace package whose entry is `dist/index.js` is not usable until its `build` has run, and a fresh checkout of a ticket has
no `dist`. The steps come from `domain/workspace/app_steps` (a build script that exists, in the same fixed shape as the start
command, with the folder it makes). A step runs only when its folder is not there yet; a build that exits with an error is a
start failure with its own state, so the person is told the build failed and why, not that the app "did not start".
Seed and migration steps are never run here: they change a database.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from pokepod.adapters.env import app_start
from pokepod.domain.execution.app_failure import AppStartFailure

BUILD_SECONDS = 900
TAIL_LINES = 20


def missing(cwd, step: dict) -> bool:
    """True when none of the step's folders is in the checkout yet (for `any`), or one of them is not."""
    base = Path(str(cwd)).resolve()

    def there(rel: str) -> bool:
        try:
            target = (base / rel).resolve()
            return (base == target or base in target.parents) and (target.is_file() or (target.is_dir() and any(target.iterdir())))
        except OSError:
            return False

    found = [there(o) for o in step.get("outputs", []) if isinstance(o, str)]
    if not found:
        return False
    return not (any(found) if step.get("any") else all(found))


def pending(cwd, steps: list[dict]) -> list[dict]:
    """The builds that Pokepod runs and that this checkout still needs."""
    return [s for s in steps if s.get("kind") == "build" and s.get("auto") and s.get("command") and missing(cwd, s)]


def ensure(cwd, steps: list[dict], *, run=None, timeout: float = BUILD_SECONDS) -> list[str]:
    """Run each build the checkout needs, in order. Returns the commands that ran. Raises an AppStartFailure (state "build")
    for the first that exits with an error or does not finish."""
    ran: list[str] = []
    for step in pending(cwd, steps):
        command = step["command"]
        try:
            done = (run or subprocess.run)(app_start.argv(app_start.under_wanted_node(command, cwd)), cwd=str(cwd), capture_output=True, text=True,
                       timeout=timeout, stdin=subprocess.DEVNULL, env=app_start.environment(), check=False)
        except subprocess.TimeoutExpired:
            raise AppStartFailure(f"building before the app starts did not finish in {int(timeout // 60)} minutes: `{command}`",
                                  command=command, state="build", exit_code=None, tail="",
                                  ask=f"Run `{command}` in the repo by hand to see why it does not finish, then try again.",
                                  finding={"kind": "build_failed", "line": "", "name": ""}) from None
        except (OSError, ValueError) as e:
            raise AppStartFailure(f"building before the app starts could not run `{command}`: {e}", command=command,
                                  state="build", exit_code=None, tail="", ask="Check that the repo's tools are installed.",
                                  finding={"kind": "build_failed", "line": "", "name": ""}) from None
        ran.append(command)
        if done.returncode != 0:
            text = app_start._ANSI.sub("", f"{done.stdout or ''}\n{done.stderr or ''}")
            lines = [l for l in text.splitlines() if l.strip()]
            raise AppStartFailure(
                f"building before the app starts failed: `{command}` exited with code {done.returncode}.\n"
                + "\n".join(lines[-TAIL_LINES:]), command=command, state="build", exit_code=done.returncode,
                tail="\n".join(lines[-TAIL_LINES:]),
                ask=f"Run `{command}` in the repo, fix what it says, then try again. {step.get('why', '')}".strip(),
                finding={"kind": "build_failed", "line": lines[-1][:300] if lines else "", "name": ""})
    return ran
