"""Starting a project's app the same way everywhere, and saying why it did not start.

A start command never gets to wait for a person: its stdin is closed and its environment says it is not interactive
(`CI=1`, no colour, a dumb terminal), so a prompt fails fast with its own text instead of hanging until the timeout. When
the app does not answer, the error says what ran, whether the process exited (and with what code) or was still running,
the last lines it printed, and whether it looked like it was asking something.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from pokepod.adapters.env import leftovers
from pokepod.domain.execution import run_env
from pokepod.domain.shared import start_error
from pokepod.domain.execution.app_failure import AppStartFailure

TAIL_LINES = 20
QUIET_SECONDS = 15  # still running and silent for this long is called out as silent
FATAL_QUIET = 10  # a real error in the log ends the wait early only when the log has then said nothing for this long
OTHER_PORT_AFTER = 5  # a listener on another port is called out once it has been there this long and the port asked for is silent
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ASKING = re.compile(r"(\?|:|\(y/n\)|\[y/N\]|\[Y/n\])\s*$", re.I)


StartFailure = AppStartFailure  # defined in the domain so the application layer can name it


def environment(base: dict | None = None, port: int | None = None) -> dict:
    """The environment a start command runs in: not a terminal, so tools that ask questions fail instead of waiting."""
    env = run_env.without_pokepod(os.environ if base is None else base)
    env.update({"CI": "1", "TERM": "dumb", "NO_COLOR": "1", "FORCE_COLOR": "0", "NONINTERACTIVE": "1",
                "DEBIAN_FRONTEND": "noninteractive", "ASTRO_TELEMETRY_DISABLED": "1", "NEXT_TELEMETRY_DISABLED": "1",
                "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0", "COREPACK_ENABLE_AUTO_PIN": "0"})
    if port is not None:
        env["PORT"] = str(port)
    return env


_SHELLISH = re.compile(r"&&|\|\||[;|<>`]|\$\(|^\s*[A-Za-z_][A-Za-z0-9_]*=")


def argv(command: str) -> list[str]:
    """The program and arguments for a command a person typed or Pokepod built. A plain command is split as before. One with
    a leading `NAME=value`, `cd dir &&`, a pipe or a `;` needs a shell to mean what it says, so it runs as `sh -c`. Without
    this `PORT=3000 npm run dev` was looked for as a program named `PORT=3000`."""
    if _SHELLISH.search(command):
        return ["/bin/sh", "-c", command]
    return shlex.split(command)


def under_wanted_node(command: str, cwd, root: str = "") -> str:
    """The command, run under the Node version the repo names when that is not the machine's and a manager has it. Never
    fails a start: anything unexpected leaves the command as it was."""
    try:
        from pokepod.adapters.env import node_runner
        return node_runner.wrap(command, cwd, root)
    except Exception:
        return command


_BARE_PYTHON = re.compile(r"(^|&&\s*)python3?(?=\s)")


def in_venv(command: str, cwd) -> str:
    """A bare `python`/`python3` command run with the checkout's own virtualenv when it has one: the install put the
    project's packages there, so the system Python would not find them."""
    if (Path(cwd) / ".venv" / "bin" / "python").exists():
        return _BARE_PYTHON.sub(lambda m: m.group(1) + ".venv/bin/python", command, count=1)
    return command


def keep_to_itself(env: dict, cwd) -> dict:
    """When the app under test is Pokepod itself, its data goes to a throwaway folder for this checkout. Without this it
    would open the default install, which is the one the person is running."""
    if not (Path(cwd) / "src" / "pokepod" / "entrypoints").is_dir():
        return env
    name = hashlib.sha256(str(Path(cwd).resolve()).encode()).hexdigest()[:12]
    return {**env, "POKEPOD_HOME": str(Path(tempfile.gettempdir()) / "pokepod-under-test" / name)}


def spawn(command: str, *, cwd: Path, env: dict, log_fd: int, track: str = "session", key: str = "",
          root: str = "") -> subprocess.Popen:
    """`launch` for a command string. A program that cannot be started, or a command whose quotes do not close, is a start
    failure with the command in it, not a bare OSError the caller never expected. A Node app runs under the version the repo
    asks for when a version manager has it (`node_runner`); `root` is the app's folder."""
    try:
        return launch(argv(under_wanted_node(in_venv(command, cwd), cwd, root)), cwd=cwd, env=keep_to_itself(env, cwd),
                      log_fd=log_fd, track=track, key=key)
    except (OSError, ValueError) as e:
        reason = (f"`{str(e).split(chr(39))[1]}` is not installed or not on PATH" if isinstance(e, FileNotFoundError)
                  and len(str(e).split(chr(39))) > 1 else str(e))
        raise StartFailure(f"the app did not start: `{command}` could not be started: {reason}", command=command,
                           state="exited", exit_code=None, tail="", ask="Check the app command in Settings > Apps.",
                           finding=None) from None


def launch(argv: list[str], *, cwd: Path, env: dict, log_fd: int, track: str = "session", key: str = "") -> subprocess.Popen:
    """Start in its own process group with stdin closed and output going to the log. It is written down (pid, start time,
    and who started it), so that if the process that started it is killed hard the app can be found and stopped later."""
    proc = subprocess.Popen(argv, cwd=cwd, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                            stdout=log_fd, stderr=subprocess.STDOUT)
    if track:
        leftovers.record(proc.pid, " ".join(argv), kind=track, key=key)
    return proc


def tail(log_path: str, lines: int = TAIL_LINES) -> str:
    """The last lines it printed, with colour codes taken out."""
    try:
        text = _ANSI.sub("", Path(log_path).read_text(errors="replace"))
    except OSError:
        return ""
    return "\n".join(text.rstrip("\n").splitlines()[-lines:])


def _asking(text: str) -> bool:
    """A last line that ends in a question or a colon, as a prompt does, without anything printed after it."""
    last = text.rstrip().splitlines()[-1].strip() if text.strip() else ""
    return bool(last) and bool(_ASKING.search(last)) and len(last) < 200


def _whole(log_path: str) -> str:
    try:
        return Path(log_path).read_text(errors="replace")[-200_000:]
    except OSError:
        return ""


def explain(command: str, *, exit_code: int | None, log_path: str, waited: float, url: str, quiet_for: float,
            secrets=()) -> StartFailure:
    """The failure for a command that did not answer: what ran, what happened to it, and the line of its log that says what
    is wrong, before the last lines it printed."""
    shown = start_error.clean(tail(log_path), secrets)
    found = start_error.find(_whole(log_path), secrets)
    if exit_code is None and found and found.kind in start_error.FATAL_KINDS:
        state, what = "reported", "is still running but has already printed the error that stops the app"
    elif exit_code is not None:
        state = "asking" if _asking(shown) else "exited"
        what = f"exited with code {exit_code}" + (" after asking for input, which cannot be answered here"
                                                  if state == "asking" else "")
    elif _asking(shown):
        state, what = "asking", "was still running and looks like it is waiting for an answer to a question"
    elif not shown.strip():
        state, what = "silent", f"was still running but printed nothing in {int(waited)}s and never listened"
    else:
        state = "silent" if quiet_for >= QUIET_SECONDS else "slow"
        what = (f"was still running after {int(waited)}s but never listened at {url}"
                + (f" and printed nothing for the last {int(quiet_for)}s" if state == "silent" else ""))
    body = shown if shown.strip() else "(it printed nothing)"
    lead = f"\nThe line that says why: {found.line}\nMatched as: {found.label}." if found else ""
    message = (f"the app did not start: `{command}` {what}{lead}\n"
               f"The last {TAIL_LINES} lines it printed:\n{body}")
    return StartFailure(message, command=command, state=state, exit_code=exit_code, tail=shown, finding=found.as_dict() if found else None)


def listeners(pid: int, *, run=subprocess.run) -> list[tuple[str, int]]:
    """The TCP ports the process and everything it started are listening on, as (host, port): `*` for every address,
    `[::1]` for the IPv6 loopback only. Empty when they cannot be read (no `ps` or `lsof`): nothing is claimed then."""
    try:
        table = run(["ps", "-A", "-o", "pid=,ppid=,pgid="], capture_output=True, text=True, timeout=5).stdout
        rows = [tuple(int(x) for x in line.split()) for line in table.splitlines() if len(line.split()) == 3]
        mine = {pid} | {p for p, _, g in rows if g == pid}
        grew = True
        while grew:  # children that left the process group are still its children
            grew = False
            for p, parent, _ in rows:
                if parent in mine and p not in mine:
                    mine.add(p)
                    grew = True
        out = run(["lsof", "-nP", "-a", "-iTCP", "-sTCP:LISTEN", "-p", ",".join(map(str, sorted(mine))), "-Fn"],
                  capture_output=True, text=True, timeout=8).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    found = []
    for line in out.splitlines():
        if line.startswith("n") and ":" in line:
            host, _, port = line[1:].rpartition(":")
            if port.isdigit():
                found.append((host or "*", int(port)))
    return sorted(set(found))


def _port_of(url: str) -> int | None:
    try:
        return urllib.parse.urlsplit(url).port
    except ValueError:
        return None


def ignored_port(found: list[tuple[str, int]], asked: int | None, answers=None) -> dict | None:
    """What the listeners say about the port the app was given: {kind, port, host} when it listens somewhere else (or only on
    the IPv6 loopback, which 127.0.0.1 cannot reach), None when it listens where it was told or says nothing yet."""
    if asked is None or not found:
        return None
    on_asked = [h for h, p in found if p == asked]
    if on_asked:
        if all(h.startswith("[::") for h in on_asked):
            return {"kind": "ipv6_only", "port": asked, "host": on_asked[0]}
        return None
    answers = answers or (lambda port: True)
    for host, port in found:
        if port != asked and answers(port):  # a port that answers HTTP is the app; a debug or bridge port does not
            return {"kind": "other_port", "port": port, "host": host}
    return None


def says_ignored(url: str, hit: dict, command: str, tail_text: str) -> StartFailure:
    asked = _port_of(url)
    if hit["kind"] == "ipv6_only":
        what = f"is running and listens on port {asked}, but only on the IPv6 loopback ({hit['host']}), which {url} cannot reach"
        ask = "Start it with an address of 127.0.0.1 (for example `--host 127.0.0.1`)."
    else:
        what = f"is running but ignored the port it was given: it asked for {asked} and listens on {hit['port']}"
        ask = ("Pass the port to the server itself, inside the quoted command (for example "
               "`sst bind \"astro dev --port {port} --host 127.0.0.1\"`), so the app listens where Pokepod looks.")
    message = (f"the app did not start where it was told: `{command}` {what}.\n{ask}\n"
               f"The last {TAIL_LINES} lines it printed:\n{tail_text or '(it printed nothing)'}")
    line = (f"The app listens on port {asked} only on the IPv6 loopback ({hit['host']}), which {url} cannot reach"
            if hit["kind"] == "ipv6_only" else f"The app ignored its port: it was given {asked} and listens on {hit['port']}")
    return StartFailure(message, command=command, state="other_port", exit_code=None, tail=tail_text, ask=ask,
                        finding={"kind": hit["kind"], "line": line, "name": str(hit["port"])})


def wait_for(proc: subprocess.Popen, url: str, *, command: str, log_path: str, timeout: float, settle: float = 0.0,
             clock=time.time, sleep=time.sleep, probe=None, secrets=(), find_listeners=None, answers_on=None) -> float:
    """Return how long it took, when `url` answers; raise StartFailure when the process exits first or the time runs out.
    The process is stopped on failure only by the caller. `settle` waits and asks again, for an address that must stay up.

    What the log says never decides the matter while the app may still come up. If the address answers, it started, whatever
    the log holds. A warning is not an error, and a real error in the log ends the wait early only when the app has then
    printed nothing for FATAL_QUIET seconds: a slow boot (`sst bind`, `docker compose`) prints errors it recovers from."""
    probe = probe or _answers(url)
    find_listeners = find_listeners or (lambda: listeners(proc.pid))
    answers_on = answers_on or _answers_on(url)
    asked = _port_of(url)
    began = clock()
    deadline = began + timeout
    last_size, last_change = -1, began
    other_since = None
    while clock() < deadline:
        code = proc.poll()
        if code is not None:
            raise explain(command, exit_code=code, log_path=log_path, waited=clock() - began, url=url, quiet_for=0,
                          secrets=secrets)
        try:
            probe()
            if settle:
                sleep(settle)
                probe()
            return clock() - began
        except Exception:
            size = _size(log_path)
            if size != last_size:
                last_size, last_change = size, clock()
            elif clock() - last_change >= FATAL_QUIET and start_error.fatal(_whole(log_path)):
                # it said what is wrong and has said nothing since: waiting out the clock only delays the answer
                raise explain(command, exit_code=proc.poll(), log_path=log_path, waited=clock() - began, url=url,
                              quiet_for=clock() - last_change, secrets=secrets)
            if asked is not None and clock() - began >= OTHER_PORT_AFTER:
                hit = ignored_port(find_listeners(), asked, answers_on)
                if hit is None:
                    other_since = None
                else:
                    other_since = other_since if other_since is not None else clock()
                    if clock() - other_since >= OTHER_PORT_AFTER:  # it stayed there: the port it was given is not coming
                        raise says_ignored(url, hit, command, start_error.clean(tail(log_path), secrets))
            sleep(0.5)
    raise explain(command, exit_code=proc.poll(), log_path=log_path, waited=clock() - began, url=url,
                  quiet_for=clock() - last_change, secrets=secrets)


def _answers_on(url: str):
    """Does anything answer HTTP at this host on another port?"""
    base = urllib.parse.urlsplit(url)

    def ask(port: int) -> bool:
        try:
            urllib.request.urlopen(f"{base.scheme}://{base.hostname}:{port}/", timeout=2).close()
            return True
        except urllib.error.HTTPError:
            return True
        except Exception:
            return False
    return ask


def _answers(url: str):
    """Any HTTP reply means the server is up, even a 500: whether the page renders is a separate question (app_probe)."""
    def ask() -> None:
        try:
            urllib.request.urlopen(url + "/", timeout=2).close()
        except urllib.error.HTTPError:
            return
    return ask


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0
