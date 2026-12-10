"""The tools an agent run uses on its own machine: its git worktree, the project's app, and the app's login."""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import signal
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path

from pokepod.adapters.workspace.git import default_branch
from pokepod.adapters.browser import check as browser_check_run
from pokepod.adapters.browser import session_store
from pokepod.adapters.env import app_probe, app_start, leftovers, local_app
from pokepod.domain.workspace import app_alternatives, app_boot, app_login, credential_files
from pokepod.adapters.runner import app_lock, shell
from pokepod.adapters.runner.commits import BranchRewriter, formatted, repo_rules
from pokepod.adapters.runner.history import GitHistory
from pokepod.adapters.runner import deps
from pokepod.adapters.workspace.git import GitWorkspace
from pokepod.domain.execution import run_env
from pokepod.domain.execution import login_form, sign_in
from pokepod.domain.execution.app_failure import AppLoginMissing, AppSessionNeeded, AppStartFailure
from pokepod.domain.execution.gateway_rules import MAX_FETCH_BYTES, bot_password, runner_headers
from pokepod.domain.shared.browser import VIEWPORTS  # screenshots are saved outside the worktree, so no commit picks them up


def _has_conflict_markers(path: Path) -> bool:
    if not path.is_file():
        return False  # deleted to resolve it
    return any(line.startswith(("<<<<<<< ", ">>>>>>> ")) for line in path.read_text(errors="replace").splitlines())


class WorktreeToolbox:
    def __init__(self, *, worktree: Path | None, key: str, test_cmd: str = "", home: Path | None = None,
                 protected: tuple[str, ...] = (), install_cmd: str = "", build_cmd: tuple[str, ...] = (),
                 commit_style: str = "conventional"):
        self._style, self._committed = commit_style, ("", "")
        self._build_cmd = tuple(build_cmd)
        self._install_cmd = install_cmd
        self._worktree = worktree
        self._key = key
        self._test_cmd = test_cmd
        self._home = home  # the private HOME commands get; None means a new empty one for each call
        self._protected = protected  # the pokepod database and config: no command may read them

    def worktree_path(self) -> str:
        if self._worktree is None:
            raise ValueError("no worktree for this run")
        return str(self._worktree)

    def realpath(self, path: str) -> str:
        return shell.realpath(path)

    def run_steps(self, steps, timeout: float) -> dict:
        """Run the steps `run_command` allowed, in the worktree, scrubbed and sandboxed. See adapters.runner.shell."""
        try:
            deps.ensure(Path(self.worktree_path()), self._install_cmd)
        except deps.InstallFailed:
            pass  # the command still runs: it may not need them, and says so itself if it does
        return shell.ScopedShell(Path(self.worktree_path()), home=self._home, protected=self._protected).run(steps, timeout)

    def head(self) -> str:
        if self._worktree is None:
            raise ValueError("no worktree for this run")
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=self._worktree, capture_output=True, text=True,
                              check=True).stdout.strip()

    def branch_ids(self) -> list[str]:
        """The ids of the commits this ticket's branch adds to the default branch on origin, oldest first. Empty when
        there is nothing to compare with."""
        if self._worktree is None:
            raise ValueError("no worktree for this run")
        name = default_branch(self._worktree)
        out = subprocess.run(["git", "rev-list", "--reverse", f"refs/remotes/origin/{name}..HEAD"], cwd=self._worktree,
                             capture_output=True, text=True)
        return out.stdout.split() if out.returncode == 0 else []

    def stray_commits(self) -> tuple[bool, list[str]]:
        return GitWorkspace(self._worktree).stray_commits(self._key)

    def commit_rules(self) -> str:
        """What a message has to satisfy here, in words for the agent."""
        if self._style == "key":
            return "This repo wants `KEY: message`; Pokepod adds the key. Write only the message."
        how = repo_rules(self._worktree).summary() if self._worktree else "Pokepod default"
        return ("Write `type: what changed` and an optional body. Do not put the ticket key in it: Pokepod adds it as a "
                f"trailer and wraps long lines. Rules: {how}.")

    def commit_record(self) -> str:
        """The message last written and the rules it was held to, for the run record."""
        message, rules = self._committed
        return f"{message}\n\nRules: {rules}" if message else ""

    def _rewriter(self) -> BranchRewriter:
        return BranchRewriter(self._worktree, self._key, self._style)

    def repair_commit_keys(self) -> int:
        """Add the ticket key to the branch's commits that lack it. Local, unpushed branches only. Returns how many."""
        return self._rewriter().add_the_key()

    def _history(self) -> GitHistory:
        if self._worktree is None:
            raise ValueError("no worktree for this run")
        return GitHistory(self._worktree, self._key)

    def git_log(self, path: str = "", n: int = 20, since: str = "", author: str = "", grep: str = "") -> dict:
        return self._history().log(path, n, since, author, grep)

    def git_blame(self, path: str, start: int = 1, end: int = 0) -> dict:
        return self._history().blame(path, start, end)

    def git_show(self, commit: str, path: str = "") -> dict:
        return self._history().show(commit, path)

    def git_branch_commits(self) -> dict:
        return self._history().branch_commits()

    def reword_commit(self, message: str) -> tuple[str, str]:
        rewriter = self._rewriter()
        ids = rewriter.reword(message)
        self._committed = rewriter.last
        return ids

    def squash_branch(self, message: str) -> tuple[str, str]:
        rewriter = self._rewriter()
        ids = rewriter.squash(message)
        self._committed = rewriter.last
        return ids

    def _rev(self, *args: str) -> str:
        proc = subprocess.run(["git", *args], cwd=self.worktree_path(), capture_output=True, text=True, check=False)
        return proc.stdout.strip() if proc.returncode == 0 else ""

    def _main(self) -> str:
        name = default_branch(self.worktree_path())
        return f"origin/{name}" if self._rev("rev-parse", "--verify", "--quiet", f"origin/{name}") else name

    def changed_files(self) -> list[str]:
        """The files the branch's commits change compared with main. What an app or a test run leaves behind is not one."""
        return self._rev("diff", "--name-only", f"{self._main()}...HEAD").splitlines()

    def uncommitted(self) -> bool:
        return bool(self._rev("status", "--porcelain"))

    def compare_base(self, approved: str = "") -> tuple[str, str]:
        """(name, commit) a browser check compares with: the commit QA last approved, when the branch has moved on from
        it, else where the branch left main."""
        head = self.head()
        if approved and approved != head and subprocess.run(
                ["git", "merge-base", "--is-ancestor", approved, head], cwd=self.worktree_path(), capture_output=True,
                check=False).returncode == 0:
            return "last approved", approved
        main = self._main()
        commit = self._rev("merge-base", main, "HEAD")
        if not commit:
            raise RuntimeError(f"could not find where this branch left {main}")
        return "main", commit

    def diff(self, path: str = "") -> tuple[str, str]:
        if self._worktree is None:
            raise ValueError("no worktree for this run")
        return GitWorkspace(self._worktree).checked_out_change(path)

    def run_build(self) -> dict:
        """Run the build commands the person set, in order, stopping at the first that fails. The agent chooses none."""
        if not self._build_cmd:
            return {"configured": False, "note": "no build command is set (Settings, Tests and app)"}
        if self._worktree is None:
            raise ValueError("no worktree for this run")
        try:
            deps.ensure(self._worktree, self._install_cmd)
        except deps.InstallFailed as e:
            return {"configured": True, "exit_code": 1, "command": "install", "output_tail": str(e)[-4000:]}
        output = ""
        for command in self._build_cmd:
            try:
                proc = subprocess.run(app_start.argv(app_start.in_venv(command, self._worktree)), cwd=self._worktree, capture_output=True,
                                      text=True, timeout=900, check=False, env=run_env.without_pokepod(os.environ))
                code, output = proc.returncode, (proc.stdout + proc.stderr)[-4000:]
            except (OSError, ValueError, subprocess.TimeoutExpired) as e:
                code, output = 1, str(e)[-4000:]
            if code != 0:
                return {"configured": True, "exit_code": code, "command": command, "output_tail": output}
        return {"configured": True, "exit_code": 0, "command": " && ".join(self._build_cmd), "output_tail": output}

    def run_tests(self) -> dict:
        if not self._test_cmd or self._worktree is None:
            raise ValueError("no test command is configured for this run")
        try:
            deps.ensure(self._worktree, self._install_cmd)
        except deps.InstallFailed as e:
            return {"exit_code": 1, "output_tail": str(e)[-4000:]}
        proc = subprocess.run(app_start.argv(app_start.in_venv(self._test_cmd, self._worktree)), cwd=self._worktree, capture_output=True,
                              text=True, timeout=900, check=False,
                              env=app_start.keep_to_itself(run_env.without_pokepod(os.environ), self._worktree))
        return {"exit_code": proc.returncode, "output_tail": (proc.stdout + proc.stderr)[-4000:]}

    def commit(self, message: str) -> str:
        wt = self._worktree
        if wt is None:
            raise ValueError("no worktree for this run")
        merging = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "MERGE_HEAD"], cwd=wt,
                                 capture_output=True, check=False).returncode == 0
        if merging:
            unmerged = subprocess.run(["git", "diff", "--name-only", "--diff-filter=U"], cwd=wt, capture_output=True,
                                      text=True, check=True).stdout.split()
            marked = [f for f in unmerged if _has_conflict_markers(wt / f)]
            if marked:
                raise RuntimeError(f"resolve the conflict markers first: {', '.join(marked)}")
        message, rules = formatted(wt, self._key, message, self._style)  # merge or not; refused before anything is staged
        subprocess.run(["git", "add", "-A"], cwd=wt, check=True, capture_output=True)
        proc = subprocess.run(["git", "commit", "-m", message], cwd=wt, capture_output=True, text=True, check=False)
        if proc.returncode != 0 and "nothing to commit" not in (proc.stdout + proc.stderr):
            raise RuntimeError(proc.stderr.strip() or "git commit failed")
        self._committed = (message, rules) if proc.returncode == 0 else ("", "")
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=wt, capture_output=True, text=True,
                              check=True).stdout.strip()


def _same_host(url: str, base: str) -> bool:
    """True for the app's own host on any port (the app's API often runs on a second port). Other hosts are refused."""
    from urllib.parse import urlsplit
    a, b = urlsplit(url), urlsplit(base)
    return a.scheme in ("http", "https") and a.hostname == b.hostname


def _allowed(request, base: str) -> bool:
    """The app's own host, and any GET for a page's scripts and styles (cookies never go to other hosts).
    Anything else that leaves the app (a POST, a write) is refused."""
    return _same_host(request.url, base) or request.method == "GET"


def _pick_port(wanted: int) -> int:
    """This run's slot port when it is free; any free port when something else holds it (an app a run left behind), so a busy
    slot never stops the app from starting."""
    for ask in ((wanted,) if wanted else ()) + (0,):
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", ask))
                return sock.getsockname()[1]
        except OSError:
            continue
    raise OSError("no free local port")


def _install_failure(e: "deps.InstallFailed", app_cmd: str, login_files=None) -> AppStartFailure:
    """The install that comes before an app starts, failed: the same kind of failure as an app that will not start, so it
    reaches the person as a flag with the cause and the fix. When the registry wants a login and the main checkout has a
    registry login file this checkout does not, the ask is whether to carry it (`login_files` lists the undecided ones)."""
    why = e.why
    finding = {"kind": f"install_{why.kind}", "line": why.line, "name": ""} if why else None
    ask = why.fix if why and why.fix else "Install the repo's dependencies by hand once, then try again."
    if why and why.kind == "registry_auth":
        try:
            files = list(login_files() or []) if login_files else []
        except Exception:
            files = []
        if files:
            ask = credential_files.fix_for_registry(files)
    return AppStartFailure(str(e), command=e.command or app_cmd, state="install", exit_code=None, tail=e.tail, ask=ask,
                           finding=finding)


def _port_taken(url: str) -> bool:
    """True when something is listening on this local address (any HTTP answer, or a refused-free socket)."""
    import socket as _socket
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    host, port = parts.hostname or "127.0.0.1", parts.port or (443 if parts.scheme == "https" else 80)
    with _socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex((host, port)) == 0


@dataclass(frozen=True)
class AppSettings:
    role: str
    key: str = ""  # the ticket this run is for: it names who holds a lock and what an app was started for
    worktree: Path | None = None
    app_cmd: str = ""  # the project's own command to start its app; "{port}" is replaced
    app_url: str = ""  # an app already running; used instead of starting one
    app_port: int = 0  # the port for this run's app (a base port plus the run's slot); 0 picks any free one
    bot_email: str = ""
    bot_credentials: Path | None = None
    bot_app: str = "http://127.0.0.1:3002"  # the local app; bots sign in through its login form
    runner_secret: str = ""  # sent to runner_secret_host only
    runner_secret_host: str = ""  # the dev deploy's hostname, nothing else
    screens_dir: str = ""  # where screenshot_page saves PNGs; a new temp folder when empty
    install_cmd: str = ""  # "" finds one in the checkout
    app_name: str = ""  # the registry app this session runs ("" for the one command a repo always had)
    email_env: str = ""  # the NAMES of the variables that hold this app's test account; the values are never stored
    password_env: str = ""
    start_timeout: int = 0  # seconds the person saved for this app to answer; 0 is by the kind of command
    boot_seconds: int = 0  # how long its last successful start took; the wait follows it
    on_boot: object = None  # called with the seconds a successful start took, to be written down for the next wait
    login_files: object = None  # called for the untracked registry login files nobody decided about yet (to ask on an install 401)
    login: object = None  # how QA signs in, as the person saved it: {how: form | json | session, path, user_field, password_field}
    session_file: str = ""  # where the browser session the person saved for this app lives ("" when none can be)
    route: str = ""  # a page that needs a sign-in, to tell whether a saved session still works
    app_root: str = ""  # the app's folder in the repo ("" for the root): where its Node version is read from
    prepare: object = None  # called with the checkout before a start: builds the app needs first (raises AppStartFailure)
    alternatives: object = None  # called when the app answers with an error page: the other commands worth a try for this app


class LocalAppSession:
    """The app as one run uses it. Holds the process it started and the bot's session cookies."""

    def __init__(self, settings: AppSettings):
        self._s = settings
        self._app: subprocess.Popen | None = None
        self._port: int | None = None
        self._use: str | None = None  # the other command this run is trying after the saved one answered with an error page
        self._trying = False
        self.switched: dict | None = None  # {saved, used, tried}: the run used another command than the saved one
        self._external: str | None = None
        self._bot_jar = None
        self._sso_host = ""  # the other site a signed-out visit was sent to, when the sign-in is not this app's own
        self._log_path = ""

    @property
    def app_pid(self) -> int | None:
        return self._app.pid if self._app is not None else None

    @property
    def log_path(self) -> str:
        """Where the app started last writes its output."""
        return self._log_path

    def cookies(self, url: str) -> list[dict]:
        """The bot's session for the app at `url`, for the browser. A bot that signs in at this very address signs in
        again first, because the app was just started."""
        if self._bot_jar is None and (self._s.login or {}).get("how") == app_login.SESSION:
            self._login_with_session(url)  # the person's saved session; says exactly what to do when it is missing or expired
        if self._bot_jar is not None and self._s.bot_email and self._s.bot_app.rstrip("/") == url.rstrip("/"):
            try:
                self.bot_login()
            except Exception:
                pass  # the pages then render signed out, on both sides alike
        return [{"name": c.name, "value": c.value, "url": url} for c in (self._bot_jar or [])]

    def browser_check(self, *, key: str, targets: list[dict], viewports: list[str], base: tuple[str, str],
                      head: tuple[str, str], out_dir: str = "", base_root: str = "", threshold: float | None = None,
                      large: float | None = None) -> dict:
        """Render the targets on the base and on this worktree, each started with the project's app command, and compare.
        Any app this session started is stopped first. See adapters.browser.check."""
        s = self._s
        if not s.app_cmd or s.worktree is None:
            raise ValueError("a browser check needs the project's app command (agents.app_cmd), to start the base and "
                             "the branch")
        self.stop_app()
        out = Path(out_dir) if out_dir else Path(tempfile.mkdtemp(prefix="pokepod-browser-"))
        secrets = self._login_secrets()

        def make_app(checkout: Path) -> "LocalAppSession":
            session = LocalAppSession(replace(s, worktree=checkout))
            session._bot_jar = self._bot_jar
            return session

        fixed = bool(s.app_url) and "{port}" not in s.app_cmd
        host = browser_check_run.app_host(s.app_url) if fixed else ""
        runner = browser_check_run.BrowserCheck(
            worktree=s.worktree, key=key, base_root=Path(base_root) if base_root else out.parent / "browser-base",
            make_app=make_app, any_port=fixed, secrets=(*secrets, s.runner_secret),
            launch=lambda: browser_check_run.launch_chromium(host))
        report = runner.run(
            targets=targets, viewports=viewports, base=base, head=head, out_dir=out,
            threshold=browser_check_run.DEFAULT_THRESHOLD if threshold is None else threshold,
            large=browser_check_run.DEFAULT_LARGE if large is None else large)
        return {**report, "dir": str(out)}

    def _headers(self, url: str) -> dict[str, str]:
        return runner_headers(url, self._s.role, self._s.runner_secret, self._s.runner_secret_host)

    def start_app(self) -> dict:
        s = self._s
        if s.app_url and not s.app_cmd and local_app.answers(s.app_url):
            # Only with no start command: borrow the app that is already running.
            self._external = s.app_url.rstrip("/")
            return {"url": self._external, "running": "already running"}
        if not s.app_cmd or s.worktree is None:
            raise ValueError("no app command is configured for this project")
        if self._app is not None and self._app.poll() is None:  # already up: say where, whichever way it was started
            return {"url": self._external or f"http://127.0.0.1:{self._port}", "log": self._log_path}
        leftovers.reap()  # an app a killed run left behind holds its port for no one: stop it before choosing one
        port = _pick_port(s.app_port)
        try:
            deps.ensure(s.worktree, s.install_cmd)
        except deps.InstallFailed as e:  # the person is told the install failed and why, not that the app "did not start"
            raise _install_failure(e, s.app_cmd, s.login_files) from e
        if callable(s.prepare):  # a package the app imports is built into dist: made here, in this checkout, before the start
            s.prepare(s.worktree)
        cmd = (self._use or s.app_cmd).replace("{port}", str(port))
        # A command with a fixed address (make go serves on 3002): wait for app_url instead of a new port.
        fixed = bool(s.app_url) and "{port}" not in (self._use or s.app_cmd)
        if fixed:
            url = s.app_url.rstrip("/")
            # A process left from an earlier run may still hold the port: wait for it to go, never test it.
            # One app at a time on these ports, across every process: hold a file lock until stop_app. The lock says who
            # holds it and who waits (Apps page), and a run that waits too long is told who, not that the app failed.
            self._lock = app_lock.AppLock(f"{s.key} ({s.role})")
            self._lock.acquire()
            # make go also needs the service ports; all of them must be free before we start.
            service_urls = [url, "http://127.0.0.1:8091", "http://127.0.0.1:8092", "http://127.0.0.1:8093"]
            deadline_free = time.time() + 90
            while True:
                busy = [u for u in service_urls if _port_taken(u)]
                if not busy:
                    break
                if time.time() > deadline_free:
                    self._lock.release()  # not ours to hold: nothing was started
                    self._lock = None
                    raise RuntimeError(f"still in use from another process: {', '.join(busy)}; stop it, then start again")
                time.sleep(2)
        log_fd, log_path = tempfile.mkstemp(prefix="pokepod-app-", suffix=".log")
        self._log_path = log_path
        env = app_start.environment(port=None if fixed else port)
        try:
            self._app = app_start.spawn(cmd, cwd=s.worktree, env=env, log_fd=log_fd, key=s.key, root=s.app_root)
        finally:
            os.close(log_fd)
        self._port = None if fixed else port
        if not fixed:
            url = f"http://127.0.0.1:{port}"
        try:  # make go builds and starts four services, so a fixed address gets longer
            took = app_start.wait_for(self._app, url, command=cmd, log_path=self._log_path,
                                      timeout=app_boot.budget(cmd, fixed=fixed, saved=s.start_timeout, recorded=s.boot_seconds),
                                      settle=3.0 if fixed else 0.0)
            if callable(s.on_boot):
                try:
                    s.on_boot(took)
                except Exception:
                    pass  # not being able to write the time down never fails a start that worked
        except app_start.StartFailure:
            self.stop_app()
            raise
        seen = app_probe.render_check(url, "", app_start.tail(self._log_path))
        # A page that asks for a sign-in is a working app (QA signs in with bot_login); an error page is not.
        if seen is not None and not seen["ok"] and seen["cause"] != "login":
            tail = app_start.tail(self._log_path)
            self.stop_app()
            failure = app_start.StartFailure(
                f"the app answered at {url}, but / came back as HTTP {seen['status']}.\n{seen['ask']}\n"
                f"The page said: {seen['page'][:400]}", command=cmd, state="broken", exit_code=None,
                tail=tail, ask=seen["ask"])
            if fixed:
                raise failure
            return self._try_the_others(failure, seen)
        if fixed:
            self._external = url  # the tools fetch and screenshot this address
        return {"url": url, "log": self._log_path}

    def _try_the_others(self, failure, seen: dict) -> dict:
        """The app started but answered with an error page. Try the other commands for this app, once each and in order, and
        say which worked. Only for this run: the saved command is not changed. Raises `failure`, with what was tried, when
        none renders."""
        s = self._s
        if self._trying or not callable(s.alternatives):
            raise failure
        current = self._use or s.app_cmd
        try:
            found = app_alternatives.others(list(s.alternatives() or []), current)
        except Exception:
            found = []
        if not found:
            raise failure
        tried = [{"command": current, "short": app_alternatives.short(current), "said": app_alternatives.said(seen)}]
        self._trying = True
        try:
            for other in found:
                self._use = other
                try:
                    result = self.start_app()
                except app_start.StartFailure as e:
                    tried.append({"command": other, "short": app_alternatives.short(other), "said": app_alternatives.reason(e)})
                    continue
                self.switched = {"saved": s.app_cmd, "used": other, "tried": tried}
                return {**result, "note": app_alternatives.summary(tried, other), "command": other}
        finally:
            self._trying = False
            if self.switched is None:
                self._use = None
        failure.args = (f"{failure.args[0]}\nOther ways to start this app were tried: {app_alternatives.summary(tried)}",)
        raise failure

    def _log_tail(self) -> str:
        return app_start.tail(self._log_path)

    def _base_url(self) -> str:
        if self._external is not None:
            return self._external
        if self._app is None or self._app.poll() is not None or self._port is None:
            raise ValueError("the app is not running; call start_app first")
        return f"http://127.0.0.1:{self._port}"

    def screenshot_page(self, path: str, viewports: list[str] | None = None) -> dict:
        """Render a page in a headless Chromium at each viewport, full length, and save a PNG of each.

        Each result says whether the page scrolls sideways at that width.
        """
        from playwright.sync_api import sync_playwright  # imported here: only this tool needs the browser

        names = list(viewports) if viewports else list(VIEWPORTS)
        unknown = [n for n in names if n not in VIEWPORTS]
        if unknown:
            raise ValueError(f"unknown viewport(s) {unknown}; choose from {list(VIEWPORTS)}")
        base = self._base_url()
        url = f"{base}{path}"
        out_dir = Path(self._s.screens_dir) if self._s.screens_dir else Path(tempfile.mkdtemp(prefix="pokepod-screens-"))
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        cookies = [{"name": c.name, "value": c.value, "url": base} for c in (self._bot_jar or [])]

        results = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                for name in names:
                    width, height, mobile = VIEWPORTS[name]
                    ctx = browser.new_context(viewport={"width": width, "height": height}, is_mobile=mobile,
                                              has_touch=mobile, device_scale_factor=2)  # 2x: small icons stay legible


                    if cookies:
                        ctx.add_cookies(cookies)
                    page = ctx.new_page()
                    resp = page.goto(url, wait_until="load", timeout=60000)
                    page.wait_for_timeout(3000)  # let the page scripts fill in its data
                    shot = out_dir / f"{stamp}-{name}.png"
                    page.screenshot(path=str(shot), full_page=True)
                    m = page.evaluate("() => ({sw: document.documentElement.scrollWidth, "
                                      "cw: document.documentElement.clientWidth, "
                                      "h: document.documentElement.scrollHeight})")
                    results.append({"viewport": name, "width": width, "height": height,
                                    "http_status": resp.status if resp else None, "path": str(shot),
                                    "page_height": m["h"], "horizontal_overflow": m["sw"] > m["cw"]})
                    ctx.close()
            finally:
                browser.close()
        return {"url": url, "screenshots": results}

    def inspect_interaction(self, path: str, selector: str, viewport: str = "desktop") -> dict:
        """Click an element, then tab to it: report its outline and border at rest, after a click, and on keyboard focus.

        Saves a PNG of the element after the click. The requests are the same as screenshot_page's: local only.
        """
        from playwright.sync_api import sync_playwright

        if viewport not in VIEWPORTS:
            raise ValueError(f"unknown viewport {viewport!r}; choose from {list(VIEWPORTS)}")
        width, height, mobile = VIEWPORTS[viewport]
        base = self._base_url()
        url = f"{base}{path}"
        out_dir = Path(self._s.screens_dir) if self._s.screens_dir else Path(tempfile.mkdtemp(prefix="pokepod-screens-"))
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        cookies = [{"name": c.name, "value": c.value, "url": base} for c in (self._bot_jar or [])]
        style_js = ("(el) => { const c = getComputedStyle(el); return {outlineStyle: c.outlineStyle, "
                    "outlineColor: c.outlineColor, outlineWidth: c.outlineWidth, borderTopColor: c.borderTopColor, "
                    "borderTopWidth: c.borderTopWidth, boxShadow: c.boxShadow}; }")
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(viewport={"width": width, "height": height}, is_mobile=mobile,
                                          has_touch=mobile, device_scale_factor=1)

                if cookies:
                    ctx.add_cookies(cookies)
                page = ctx.new_page()
                resp = page.goto(url, wait_until="load", timeout=60000)
                page.wait_for_timeout(3000)  # let the page scripts fill in its data
                el = page.locator(selector).first
                if el.count() == 0:
                    raise ValueError(f"no element matches {selector!r} on {path}")
                at_rest = el.evaluate(style_js)
                el.click()
                page.wait_for_timeout(300)
                after_click = el.evaluate(style_js)
                shot = out_dir / f"{stamp}-{viewport}-click.png"
                el.screenshot(path=str(shot))
                # Keyboard: reset focus, then tab until the element has focus.
                page.evaluate("() => document.activeElement && document.activeElement.blur()")
                keyboard = None
                reached = False
                for _ in range(60):
                    page.keyboard.press("Tab")
                    if el.evaluate("(e) => document.activeElement === e"):
                        reached = True
                        keyboard = el.evaluate(style_js)
                        break
                return {"url": url, "selector": selector, "http_status": resp.status if resp else None,
                        "at_rest": at_rest, "after_click": after_click, "keyboard_focus_reached": reached,
                        "keyboard_focus": keyboard, "click_screenshot": str(shot)}
            finally:
                browser.close()

    def measure_scroll(self, path: str, selector: str, viewport: str = "desktop") -> dict:
        """Scroll an element from top to bottom in the browser and time each frame: smooth scrolling has few long frames."""
        from playwright.sync_api import sync_playwright

        if viewport not in VIEWPORTS:
            raise ValueError(f"unknown viewport {viewport!r}; choose from {list(VIEWPORTS)}")
        width, height, mobile = VIEWPORTS[viewport]
        base = self._base_url()
        url = f"{base}{path}"
        cookies = [{"name": c.name, "value": c.value, "url": base} for c in (self._bot_jar or [])]
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(viewport={"width": width, "height": height}, is_mobile=mobile,
                                          has_touch=mobile, device_scale_factor=1)

                if cookies:
                    ctx.add_cookies(cookies)
                page = ctx.new_page()
                page.goto(url, wait_until="load", timeout=60000)
                page.wait_for_timeout(3000)  # let the page scripts fill in its data
                if page.locator(selector).count() == 0:
                    raise ValueError(f"no element matches {selector!r} on {path}")
                result = page.evaluate("""async (sel) => {
                    const el = document.querySelector(sel);
                    const style = getComputedStyle(el).scrollBehavior;
                    el.scrollTop = 0;
                    const gaps = [];
                    let last = performance.now();
                    const steps = 90;
                    const max = Math.max(0, el.scrollHeight - el.clientHeight);
                    for (let i = 1; i <= steps; i++) {
                        await new Promise(r => requestAnimationFrame(() => {
                            const now = performance.now();
                            gaps.push(now - last); last = now;
                            el.scrollTop = (max * i) / steps;
                            r();
                        }));
                    }
                    const sorted = gaps.slice(1).sort((a, b) => a - b);
                    const pct = (q) => sorted[Math.min(sorted.length - 1, Math.floor(q * sorted.length))] || 0;
                    return { scrollBehavior: style, scrollable: max, frames: sorted.length,
                             p95FrameMs: Math.round(pct(0.95) * 10) / 10,
                             longFrames: sorted.filter(g => g > 33).length };
                }""", selector)
                return {"url": url, "selector": selector, "viewport": viewport, **result}
            finally:
                browser.close()

    def fetch_local(self, path: str) -> dict:
        url = f"{self._base_url()}{path}"
        req = urllib.request.Request(url, headers=self._headers(url))
        if self._bot_jar is not None:
            self._bot_jar.add_cookie_header(req)  # the bot's session, so pages render signed in
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return {"status": resp.status, "body": resp.read(MAX_FETCH_BYTES).decode(errors="replace")}
        except urllib.error.HTTPError as e:
            return {"status": e.code, "body": e.read(MAX_FETCH_BYTES).decode(errors="replace")}

    def stop_app(self) -> dict:
        self._external = None  # an app we only borrowed is never stopped
        lock = getattr(self, "_lock", None)
        if lock is not None:
            lock.release()
            self._lock = None
        if self._app is not None and self._app.poll() is None:
            # The app was started in its own session: stop the whole group, so its services stop too.
            try:
                os.killpg(self._app.pid, signal.SIGTERM)
                self._app.wait(timeout=20)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(self._app.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if self._app is not None:
            leftovers.forget(self._app.pid)
        self._app = None
        return {"stopped": True}

    # --- the bot's login --------------------------------------------------------------------

    def _password(self) -> str:
        path = self._s.bot_credentials
        if path is None or not path.exists():
            raise ValueError("no credentials file is configured for this run")
        return bot_password(path.read_text(), self._s.role)

    def _opener(self):
        if self._bot_jar is None:
            self._bot_jar = http.cookiejar.CookieJar()

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None  # keep the 303 so the login result is visible

        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._bot_jar), NoRedirect)

    def _form(self, path: str, form: dict, base: str = "") -> tuple[int, str]:
        data = urllib.parse.urlencode(form).encode()
        target = (base or self._s.bot_app).rstrip("/") + path
        req = urllib.request.Request(target, data=data, method="POST", headers=self._headers(target))
        try:
            with self._opener().open(req, timeout=20) as resp:
                return resp.status, resp.headers.get("Location", "")
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Location", "")

    def _get_page(self, url: str) -> tuple[int, str, str]:
        """(status, Location, first part of the body) of one page, redirects not followed, the bot's cookies kept."""
        req = urllib.request.Request(url, headers=self._headers(url))
        try:
            with self._opener().open(req, timeout=20) as resp:
                return resp.status, resp.headers.get("Location", ""), resp.read(200_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Location", ""), e.read(200_000).decode("utf-8", "replace")
        except OSError:
            return 0, "", ""

    def _find_login_form(self, base: str) -> "login_form.Form | None":
        """The app's own sign-in form: where a signed-out visit to `/` ends up, else the usual paths. None when the pages show
        none (then the plain `/login` with `email` and `password` is tried, as before)."""
        base = base.rstrip("/")
        seen: set[str] = set()
        self._sso_host = ""
        for start in ("/", *login_form.COMMON_PATHS):
            url = base + start
            for _ in range(5):  # follow redirects by hand, so each hop stays on the app's own host
                if url in seen:
                    break
                seen.add(url)
                status, location, body = self._get_page(url)
                found = login_form.find(body, url) if status == 200 else None
                if found:
                    return found
                if 300 <= status < 400 and location:
                    url = urllib.parse.urljoin(url, location)
                    if not _same_host(url, base):
                        self._sso_host = urllib.parse.urlsplit(url).hostname or ""  # another site's sign-in: the person's
                        break
                    continue
                break
        return None

    def _sign_in(self, base: str, user: str, password: str) -> bool | None:
        """Sign in through the app's own form, or its JSON endpoint, with the user and password given. True when it worked,
        False when it refused, None when the app shows nothing to sign in through (the caller then tries the plain `/login`).
        Raises AppSessionNeeded when the answer is another site's sign-in, a second factor or a token QA cannot carry: those
        are the person's. Nothing here is logged."""
        name = self._s.app_name or "default"
        form = None if (self._s.login or {}).get("how") == app_login.JSON else self._find_login_form(base)
        if form is None:
            if self._sso_host:
                raise AppSessionNeeded(name, sign_in.SSO, self._sso_host)
            return self._sign_in_json(base, user, password)
        if not _same_host(form.action, base):
            raise PermissionError(f"the sign-in form posts to another site ({urllib.parse.urlsplit(form.action).hostname}): "
                                  "QA signs in only to the app's own address")
        before = {(c.name, c.value) for c in (self._bot_jar or [])}
        data = urllib.parse.urlencode(form.data(user, password)).encode()
        req = urllib.request.Request(form.action, data=data, method="POST", headers=self._headers(form.action))
        status, location, body = self._send(req)
        after = {(c.name, c.value) for c in (self._bot_jar or [])}
        if login_form.succeeded(status, location, body, after != before):
            return True
        verdict = sign_in.judge(status, location, body, after != before, urllib.parse.urlsplit(base).hostname or "")
        if verdict in (sign_in.MFA, sign_in.SSO):
            raise AppSessionNeeded(name, verdict, urllib.parse.urlsplit(urllib.parse.urljoin(form.action, location)).hostname or "")
        return False

    def _send(self, req) -> tuple[int, str, str]:
        try:
            with self._opener().open(req, timeout=20) as resp:
                return resp.status, resp.headers.get("Location", ""), resp.read(200_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Location", ""), e.read(200_000).decode("utf-8", "replace")

    def _json_spec(self, base: str) -> "sign_in.JsonLogin | None":
        """Where a JSON sign-in goes: what the person recorded, else the call the app's own page and scripts make."""
        login = self._s.login or {}
        if login.get("how") == app_login.JSON and login.get("path"):
            return sign_in.JsonLogin(base.rstrip("/") + login["path"], login.get("user_field") or "email",
                                     login.get("password_field") or "password")
        return sign_in.find_json(self._login_texts(base), base.rstrip("/") + "/")

    def _login_texts(self, base: str) -> list[str]:
        """The sign-in pages of the app and the scripts they load from the app itself (never another host), as text."""
        base = base.rstrip("/")
        texts: list[str] = []
        seen: set[str] = set()
        for start in ("/", *login_form.COMMON_PATHS)[:4]:
            url = base + start
            for _ in range(4):
                if url in seen:
                    break
                seen.add(url)
                status, location, body = self._get_page(url)
                if status == 200:
                    texts.append(body)
                    for src in re.findall(r"""<script[^>]+src=["']([^"']+)["']""", body)[:4]:
                        script = urllib.parse.urljoin(url, src)
                        if _same_host(script, base) and script not in seen:
                            seen.add(script)
                            texts.append(self._get_page(script)[2])
                    break
                if 300 <= status < 400 and location:
                    url = urllib.parse.urljoin(url, location)
                    if not _same_host(url, base):
                        break
                    continue
                break
        return texts

    def _sign_in_json(self, base: str, user: str, password: str) -> bool | None:
        spec = self._json_spec(base)
        if spec is None:
            return None
        if not _same_host(spec.url, base):
            raise PermissionError(f"the JSON sign-in posts to another site ({urllib.parse.urlsplit(spec.url).hostname}): "
                                  "QA signs in only to the app's own address")
        before = {(c.name, c.value) for c in (self._bot_jar or [])}
        req = urllib.request.Request(spec.url, data=json.dumps(spec.body(user, password)).encode(), method="POST",
                                     headers={**self._headers(spec.url), "Content-Type": "application/json",
                                              "Accept": "application/json"})
        status, location, body = self._send(req)
        after = {(c.name, c.value) for c in (self._bot_jar or [])}
        verdict = sign_in.judge(status, location, body, after != before, urllib.parse.urlsplit(base).hostname or "")
        if verdict == sign_in.SIGNED_IN:
            return True
        if verdict in (sign_in.MFA, sign_in.SSO, sign_in.TOKEN_ONLY):
            raise AppSessionNeeded(self._s.app_name or "default", verdict,
                                   urllib.parse.urlsplit(urllib.parse.urljoin(spec.url, location)).hostname or "")
        return False

    def _saved_session(self) -> dict | None:
        return session_store.load(Path(self._s.session_file)) if self._s.session_file else None

    def _login_with_session(self, base: str) -> dict:
        """Sign in by the browser session the person saved: load its cookies for this app's address and check that the app
        accepts them. Says exactly what to do when there is none, it ran out, or the app no longer accepts it."""
        name = self._s.app_name or "default"
        state = self._saved_session()
        if state is None:
            raise AppSessionNeeded(name, "missing")
        mine = session_store.cookies_for(state, base)
        if not mine:
            raise AppSessionNeeded(name, "expired")
        self._bot_jar = http.cookiejar.CookieJar()
        session_store.into_jar(self._bot_jar, mine, base)
        host = urllib.parse.urlsplit(base).hostname or ""
        status, location, _ = self._get_page(base.rstrip("/") + (self._s.route or "/"))
        if status in (401, 403) or (300 <= status < 400 and (
                sign_in.is_sso_redirect(urllib.parse.urljoin(base, location), host)
                or login_form.looks_like_login(urllib.parse.urlsplit(location).path))):
            self._bot_jar = None  # it is not accepted: nothing half signed in is kept
            raise AppSessionNeeded(name, "expired")
        return {"logged_in": True, "session": "the browser session you saved"}

    def _account(self) -> tuple[str, str] | None:
        """(email, password) of the account this app's settings name by environment variable, or None when they name none.
        A name that is not set in the environment is reported by name; no value is ever stored or logged."""
        s = self._s
        if not (s.email_env or s.password_env):
            return None
        names = [n for n in (s.email_env, s.password_env) if n]
        missing = [n for n in names if not os.environ.get(n)]
        if missing or len(names) < 2:
            raise AppLoginMissing(s.app_name or "default", missing or ["(both names)"])
        return os.environ[s.email_env], os.environ[s.password_env]

    def _login_secrets(self) -> tuple[str, ...]:
        try:
            account = self._account()
            return (account[1],) if account else (self._password(),)
        except (ValueError, OSError):
            return ()

    def bot_login(self) -> dict:
        s = self._s
        if (s.login or {}).get("how") == app_login.SESSION:  # SSO, a second factor: the person signed in once, QA reuses it
            return self._login_with_session(self._base_url())
        account = self._account()
        if account:
            try:
                return self._login_with(account)
            except AppSessionNeeded:
                if self._saved_session() is not None:  # the account cannot get past it, but a session the person saved can
                    return self._login_with_session(self._base_url())
                raise
        if not s.bot_email:
            if self._saved_session() is not None:
                return self._login_with_session(self._base_url())
            raise ValueError("this run has no bot account")
        worked = self._sign_in(s.bot_app, s.bot_email, self._password())
        if worked is True:
            return {"logged_in": True, "email": s.bot_email}
        if worked is False:
            raise PermissionError(f"login failed for {s.bot_email}: the app's own sign-in form refused it")
        status, location = self._form("/login", {"email": s.bot_email, "password": self._password()})
        if status != 303 or location.startswith("/login"):
            raise PermissionError(f"login failed for {s.bot_email} (HTTP {status})")
        # The session cookie must open a page that needs a login.
        try:
            target = s.bot_app.rstrip("/") + "/search"
            req = urllib.request.Request(target, headers=self._headers(target))
            with self._opener().open(req, timeout=20) as resp:
                if resp.status != 200:
                    raise PermissionError("logged in, but the session is not accepted")
        except urllib.error.HTTPError as e:
            raise PermissionError(f"logged in, but the session check failed (HTTP {e.code})")
        return {"logged_in": True, "email": s.bot_email}

    def _login_with(self, account: tuple[str, str]) -> dict:
        """Sign in to the app this session started, with the account its settings name."""
        base = self._base_url()
        name = self._s.app_name or "default"
        worked = self._sign_in(base, account[0], account[1])
        if worked is True:
            return {"logged_in": True}
        if worked is False:
            raise PermissionError(f"login failed for the {name} app's account: its own sign-in form refused it")
        status, location = self._form("/login", {"email": account[0], "password": account[1]}, base=base)
        if status >= 400 or location.startswith("/login"):
            raise PermissionError(f"login failed for the {name} app's account (HTTP {status})")
        return {"logged_in": True}

    def bot_logout(self) -> dict:
        status, _ = self._form("/logout", {})
        self._bot_jar = None
        return {"logged_out": status in (200, 303)}
