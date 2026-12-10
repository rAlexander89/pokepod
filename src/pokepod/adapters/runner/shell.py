"""Running the commands `run_command` allowed: no shell, a scrubbed environment, a time limit that kills the whole process
group, an output cap, and (on macOS) an operating-system sandbox. What may run is decided in
`pokepod.domain.execution.command_policy`; this module only carries it out, and never decides.

The sandbox is `sandbox-exec`, present on macOS. It denies the network unless the command's pattern says it needs it, denies
reading the secret directories of the real home (~/.ssh, ~/.aws, ~/.config/gh, ~/.gnupg, ...) and the pokepod database and
config, and denies writing anywhere but the worktree, the run's private home and the temp directories. Where it is missing
(Linux) these three limits are NOT enforced on the child process, only on the command line; the result says so.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Iterable

from pokepod.domain.execution import run_env
from pokepod.domain.execution.command_policy import DEFAULT_TIMEOUT, SECRET_DIRS, Step

TAIL_CHARS = 8000        # what the agent gets back
MAX_OUTPUT_BYTES = 16 * 1024 * 1024  # a command that prints more than this is killed
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
SAFE_PATH = ("/usr/local/bin", "/opt/homebrew/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")


def realpath(path: str) -> str:
    return os.path.realpath(path)


def clean_path(inherited: str, worktree: Path) -> str:
    """The PATH a command gets: the machine's own directories, never one inside the worktree or a relative one."""
    wt = os.path.realpath(worktree)
    keep = []
    for d in inherited.split(os.pathsep) + list(SAFE_PATH):
        if not d or not os.path.isabs(d) or d in keep:
            continue
        real = os.path.realpath(d)
        if real == wt or real.startswith(wt + os.sep):
            continue
        keep.append(d)
    return os.pathsep.join(keep)


def scrubbed_env(*, home: Path, path: str, passed: dict | None = None) -> dict[str, str]:
    """Built from nothing, not filtered from the parent's: so a token the parent has cannot get through by an unlucky name.
    `passed` is the short list of the person's own names that tools need to work (`run_env.for_command`); the host's own
    values below always win over it."""
    return {**(passed or {}), **_scrubbed(home, path)}


def _scrubbed(home: Path, path: str) -> dict[str, str]:
    return {
        "PATH": path, "HOME": str(home), "TMPDIR": str(home / "tmp"), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
        "TERM": "dumb", "CI": "1", "NO_COLOR": "1",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0",
        "GIT_ASKPASS": "/usr/bin/false", "SSH_ASKPASS": "/usr/bin/false", "GIT_SSH_COMMAND": "/usr/bin/false",
    }


def _sbq(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def sandbox_profile(*, worktree: str, home: str, network: bool, real_home: str, protected: Iterable[str]) -> str:
    secrets = [f"{real_home}/{d}" for d in SECRET_DIRS] + [f"{real_home}/.config/gh"] + [p for p in protected if p]
    lines = ["(version 1)", "(allow default)"]
    if not network:
        lines.append("(deny network*)")
    lines.append("(deny file-read* " + " ".join(f"(subpath {_sbq(p)})" for p in secrets) + ")")
    writable = [worktree, home, "/dev", "/private/var/folders"]
    lines.append("(deny file-write* (require-not (require-any " + " ".join(f"(subpath {_sbq(p)})" for p in writable) + ")))")
    return "".join(lines)


class ScopedShell:
    """Runs a plan's steps one after another in the worktree and stops at the first that fails."""

    def __init__(self, worktree: Path, *, home: Path | None = None, protected: Iterable[str] = (), real_home: str = "",
                 inherited_path: str | None = None, tail: int = TAIL_CHARS, max_bytes: int = MAX_OUTPUT_BYTES):
        self._wt = Path(os.path.realpath(worktree))
        self._home = Path(home) if home is not None else None
        self._protected = [os.path.realpath(p) for p in protected if p]
        self._real_home = os.path.realpath(real_home or os.path.expanduser("~"))
        self._path = clean_path(os.environ.get("PATH", "") if inherited_path is None else inherited_path, self._wt)
        self._tail = tail
        self._max_bytes = max_bytes
        self.sandboxed = os.path.exists(SANDBOX_EXEC)

    def run(self, steps: Iterable[Step], timeout: float = DEFAULT_TIMEOUT) -> dict:
        own_home = self._home is None
        home = Path(tempfile.mkdtemp(prefix="pokepod-cmd-")) if own_home else self._home
        (home / "tmp").mkdir(parents=True, exist_ok=True)
        home = Path(os.path.realpath(home))
        try:
            out, code, timed_out, capped, started = "", 0, False, False, time.monotonic()
            for step in steps:
                res = self._one(step, home, timeout)
                out += res["output"]
                code, timed_out, capped = res["exit_code"], res["timed_out"], res["capped"]
                if timed_out or capped or code != 0:
                    break
            return {"exit_code": code, "timed_out": timed_out, "output_capped": capped, "output_tail": out[-self._tail:],
                    "duration_s": round(time.monotonic() - started, 2),
                    "network": "blocked" if self.sandboxed else "not enforced (no operating-system sandbox here)"}
        finally:
            if own_home:
                shutil.rmtree(home, ignore_errors=True)

    def _argv(self, step: Step, home: Path) -> list[str]:
        program = step.argv[0]
        found = shutil.which(program, path=self._path) if "/" not in program else (
            program if os.access(self._wt / program, os.X_OK) else None)
        if found is None:
            raise FileNotFoundError(f"{program}: command not found (on the PATH commands get, which leaves out the worktree)")
        argv = [str(self._wt / program) if "/" in program else found, *step.argv[1:]]
        if not self.sandboxed:
            return argv
        profile = sandbox_profile(worktree=str(self._wt), home=str(home), network=step.network, real_home=self._real_home,
                                  protected=self._protected)
        return [SANDBOX_EXEC, "-p", profile, *argv]

    def _one(self, step: Step, home: Path, timeout: float) -> dict:
        try:
            argv = self._argv(step, home)
        except FileNotFoundError as e:
            return {"output": f"{e}\n", "exit_code": 127, "timed_out": False, "capped": False}
        return run_bounded(argv, cwd=self._wt, env=scrubbed_env(home=home, path=self._path, passed=run_env.for_command(dict(os.environ))), timeout=timeout,
                           tail=self._tail, max_bytes=self._max_bytes)


def run_bounded(argv: list[str], *, cwd: Path, env: dict | None, timeout: float, tail: int, max_bytes: int) -> dict:
    """Run one program in its own process group, with a time limit and an output cap that kill the whole group.
    `env` None keeps the caller's environment, less Pokepod's own variables. Returns {output, exit_code, timed_out, capped}."""
    env = run_env.without_pokepod(os.environ) if env is None else env
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, start_new_session=True)
    buf, total, capped = bytearray(), [0], threading.Event()

    def kill() -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # the whole group: the command and everything it started
        except (ProcessLookupError, PermissionError):
            pass

    def read() -> None:
        while chunk := proc.stdout.read(65536):
            total[0] += len(chunk)
            buf.extend(chunk)
            keep = tail * 4  # a character is at most 4 bytes
            if len(buf) > 2 * keep:
                del buf[:-keep]
            if total[0] > max_bytes:
                capped.set()
                kill()
                return

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    timed_out = False
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill()
        code = proc.wait()
    kill()  # anything it left running in the background goes too
    reader.join(5)
    text = buf.decode(errors="replace")
    if timed_out:
        text += f"\n[killed: still running after {timeout:g}s]\n"
    if capped.is_set():
        text += f"\n[killed: more than {max_bytes // (1024 * 1024)} MiB of output]\n"
    return {"output": text, "exit_code": None if timed_out else code, "timed_out": timed_out, "capped": capped.is_set()}


def repo_file_names(path: str) -> list[str]:
    """The names at a repo's root (for preset detection); empty when it cannot be read."""
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []
