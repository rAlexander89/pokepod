"""A whole browser check: the base in a throwaway worktree, the branch where it is, the same targets against both.

The two apps run one at a time, on the same port, so a check needs no more memory or ports than start_app does. Each is
started the way start_app starts the app: the project's configured command in that checkout. The base worktree, both
apps and the browser are removed when the check ends, however it ends. Playwright is imported only here, when needed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
import uuid
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from pokepod.adapters.env import env_files
from pokepod.domain.execution.app_failure import AppSessionNeeded, AppStartFailure
from pokepod.adapters.browser.capture import LOOPBACK, SCALE, CheckTimeout, capture, shot_names
from pokepod.adapters.browser.diff import CanvasDiff
from pokepod.domain.execution import browser_report as report_rules
from pokepod.domain.execution.run_output import cut, secret_values
from pokepod.domain.shared import browser as rules

INSTALL = "python -m playwright install chromium"
TIME_LIMIT = 900  # seconds for the whole check
PORT_WAIT = 60  # seconds to wait for the first app's port to be free again
MAX_LOG = 4_000_000  # bytes of an app's log that are read
DEFAULT_THRESHOLD = 0.01  # percent of the page that must change before it counts
DEFAULT_LARGE = 10.0  # percent at which QA has to explain a change


_OURS = re.compile(r"report\.json|server-(before|after)\.log|(before|after|diff)-t\d+-[a-z0-9_-]+\.png")


class NoBrowser(RuntimeError):
    pass


def launch_chromium(app_host: str = ""):
    """(browser, close). Everything that is not on this machine (or the app's own host) goes to a proxy that is not
    there, so no page, redirect or socket can leave."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise NoBrowser(f"Playwright is not installed: pip install playwright, then {INSTALL}") from None
    playwright = sync_playwright().start()
    try:
        bypass = ",".join(dict.fromkeys(["127.0.0.1", "localhost", "[::1]", *([app_host] if app_host else [])]))
        browser = playwright.chromium.launch(headless=True, proxy={"server": "http://127.0.0.1:9", "bypass": bypass})
    except Exception as e:
        playwright.stop()
        raise NoBrowser(f"the headless browser could not start; install it with: {INSTALL} ({str(e).splitlines()[0][:200]})") \
            from None

    def close() -> None:
        try:
            browser.close()
        finally:
            playwright.stop()

    return browser, close


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:2])} failed: {proc.stderr.strip()[-300:]}")
    return proc.stdout.strip()


def _remove_worktree(repo: Path, path: Path) -> None:
    subprocess.run(["git", "worktree", "remove", "--force", str(path)], cwd=repo, capture_output=True, check=False)
    shutil.rmtree(path, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=repo, capture_output=True, check=False)


class BrowserCheck:
    """`make_app(checkout)` returns an app session for that checkout: start_app, stop_app, app_pid, log_path, cookies."""

    def __init__(self, *, worktree: Path, key: str, base_root: Path, make_app: Callable, any_port: bool = False,
                 secrets: tuple[str, ...] = (), launch: Callable = launch_chromium, differ: Callable = CanvasDiff,
                 time_limit: float = TIME_LIMIT):
        self._worktree = Path(worktree)
        self._key = key
        self._base_root = Path(base_root)
        self._make_app = make_app
        self._any_port = any_port
        self._secrets = tuple(secrets)
        self._launch = launch
        self._differ = differ
        self._limit = time_limit

    def run(self, *, targets: list[dict], viewports: list[str], base: tuple[str, str], head: tuple[str, str],
            out_dir: Path, threshold: float = DEFAULT_THRESHOLD, large: float = DEFAULT_LARGE) -> dict:
        """The report, also written to out_dir/report.json. `base` and `head` are (name, commit). It does not raise for
        what goes wrong in the check: the report's status and message say it."""
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for old in out_dir.iterdir():  # a second check in the same run replaces the first
            if _OURS.fullmatch(old.name) and not old.is_dir():
                old.unlink()
        report = {"v": 1, "id": uuid.uuid4().hex[:8], "at": int(time.time()), "status": "ok", "message": "",
                  "base": {"ref": base[0], "commit": base[1]}, "after": {"ref": head[0], "commit": head[1]},
                  "viewports": list(viewports), "threshold": threshold, "large": large, "scale": SCALE, "targets": [],
                  "errors": [], "logs": []}
        report["targets"] = [{"path": t["path"], "steps": t["steps"], "label": rules.target_line(t), "shots": []}
                             for t in targets]
        deadline = time.monotonic() + self._limit
        close = None
        secrets: set[str] = set(self._secrets) | set(secret_values(os.environ))
        sides: dict[str, dict] = {}
        base_dir = self._base_root / f"{self._key}-{report['id']}"
        try:
            browser, close = self._launch()
            self._sweep()
            try:
                self._base_root.mkdir(parents=True, exist_ok=True)
                _git(self._worktree, "worktree", "add", "--detach", str(base_dir), base[1])
                try:  # the base runs the way the branch does: with the env files the person approved
                    env_files.mirror(str(self._worktree), str(base_dir))
                except Exception:
                    pass
                sides["before"] = self._side(browser, base_dir, "before", targets, viewports, out_dir, secrets, deadline)
            except CheckTimeout:
                raise
            except Exception as e:  # the branch is still worth seeing: say the comparison is missing
                report["status"] = "no_base"
                report["message"] = f"the base ({base[0]} at {base[1][:8]}) could not be run: {e}"
            sides["after"] = self._side(browser, self._worktree, "after", targets, viewports, out_dir, secrets, deadline)
            self._compare(report, targets, viewports, sides, out_dir, self._differ(browser), threshold, large)
        except NoBrowser as e:
            report.update(status="unavailable", message=str(e))
        except Exception as e:
            report.update(status="failed", message=f"{e}" or type(e).__name__)
            if isinstance(e, AppSessionNeeded):  # QA could not sign in: only the person can make the session
                report["session_needed"] = {"app": e.app, "why": e.why, "host": e.host}
            if isinstance(e, AppStartFailure):  # the branch's own app would not start: the person must fix the command
                report["app_start"] = {"command": e.command, "state": e.state, "exit_code": e.exit_code, "tail": e.tail,
                                   "ask": e.ask, "finding": e.finding}
        finally:
            if close is not None:
                try:
                    close()
                except Exception:
                    pass
            if base_dir.exists():
                _remove_worktree(self._worktree, base_dir)
        return self._finish(report, sides, secrets, out_dir)

    def _sweep(self) -> None:
        """Base worktrees a killed check of this ticket left behind."""
        name = re.compile(re.escape(self._key) + r"-[0-9a-f]{8}")
        if self._base_root.is_dir():
            for left in self._base_root.iterdir():
                if name.fullmatch(left.name):
                    _remove_worktree(self._worktree, left)

    def _start(self, app) -> str:
        until = time.monotonic() + PORT_WAIT
        while True:
            try:
                return app.start_app()["url"]
            except OSError:  # a fixed port the first app has only just let go of
                if time.monotonic() > until:
                    raise
                time.sleep(1)

    def _side(self, browser, checkout: Path, side: str, targets, viewports, out_dir: Path, secrets: set,
              deadline: float) -> dict:
        app = self._make_app(checkout)
        marks: list[tuple[int, str, str, str]] = []
        pid = None
        try:
            url = self._start(app)
            pid = app.app_pid
            log = Path(app.log_path) if app.log_path else None

            def mark(target: str, viewport: str, step: str) -> None:
                marks.append((log.stat().st_size if log and log.exists() else 0, target, viewport, step))

            cookies = app.cookies(url)
            secrets.update(c["value"] for c in cookies)
            got = capture(browser, url, targets, viewports, out_dir, side, cookies=cookies, any_port=self._any_port,
                          mark=mark, deadline=deadline)
            secrets.update(got["cookies"])
        finally:
            pid = pid or app.app_pid
            log_path = app.log_path
            app.stop_app()
            if pid:  # anything the app left in its process group
                try:
                    os.killpg(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            text = ""
            if log_path and os.path.exists(log_path):
                with open(log_path, "rb") as f:
                    text = f.read(MAX_LOG).decode(errors="replace")
                os.unlink(log_path)  # the full log may hold anything: only the redacted excerpt is kept
        got["log"] = text
        got["events"] += self._server_events(text, marks)
        return got

    @staticmethod
    def _server_events(text: str, marks) -> list[dict]:
        events = []
        for offset, headline, block in report_rules.log_entries(text):
            where = ("", "", "startup")
            for at, target, viewport, step in marks:
                if at <= offset:
                    where = (target, viewport, step)
            events.append({"category": "server", "kind": "log", "message": headline, "detail": block, "target": where[0],
                           "viewport": where[1], "step": where[2], "at": int(time.time())})
        return events

    def _compare(self, report, targets, viewports, sides, out_dir: Path, differ, threshold: float, large: float) -> None:
        before = sides.get("before", {}).get("shots", {})
        after = sides["after"]["shots"]
        for number, target in enumerate(targets):
            for name in shot_names(target):
                for viewport in viewports:
                    where = (number, name, viewport)
                    was, now = before.get(where), after.get(where)
                    if was is None and now is None:
                        continue
                    shot = {"shot": name, "viewport": viewport, "before": was, "after": now, "diff": None, "pct": None,
                            "changed": report["status"] != "no_base", "large": False}
                    if was and now:
                        one, two = (out_dir / was).read_bytes(), (out_dir / now).read_bytes()
                        pct, image = differ.compare(one, two)
                        shot["diff"] = f"diff-t{number}-{name}-{viewport}.png"
                        (out_dir / shot["diff"]).write_bytes(image)
                        shot.update(pct=round(pct, 4), changed=pct > threshold, large=pct >= large)
                    report["targets"][number]["shots"].append(shot)

    def _finish(self, report: dict, sides: dict, secrets: set, out_dir: Path) -> dict:
        """Classify the errors, hide every secret, and write the report and the log excerpts."""
        hide = tuple(sorted((s for s in secrets if s and len(s) >= 6), key=len, reverse=True))

        def clean(event: dict) -> dict:
            out = dict(event)
            if out["category"] == "network":
                out["message"] = report_rules.safe_url(out["message"], hide)
            for name in ("message", "source", "step", "target", "detail"):
                if out.get(name):
                    out[name] = cut(report_rules.scrub(out[name], hide), 4000 if name == "detail" else report_rules.MAX_MESSAGE)
            return out

        before = [clean(e) for e in sides.get("before", {}).get("events", [])]
        after = [clean(e) for e in sides.get("after", {}).get("events", [])]
        if "after" in sides:
            report["errors"] = report_rules.classify(before, after)
        for side, got in sides.items():
            excerpt = "\n".join(block for _, _, block in report_rules.log_entries(got.get("log", "")))
            if excerpt:
                name = f"server-{side}.log"
                (out_dir / name).write_text(report_rules.scrub(excerpt, hide)[-200_000:] + "\n")
                report["logs"].append(name)
        for target in report["targets"]:
            target["label"] = report_rules.scrub(target["label"], hide)
            target["steps"] = [{k: report_rules.scrub(v, hide) for k, v in s.items()} for s in target["steps"]]
            target["path"] = report_rules.scrub(target["path"], hide)
        report["message"] = cut(report_rules.scrub(report["message"], hide), 600)
        report["summary"] = report_rules.summary(report)
        (out_dir / "report.json").write_text(json.dumps(report, indent=1) + "\n")
        return report


def app_host(url: str) -> str:
    host = urlsplit(url).hostname or ""
    return "" if host in LOOPBACK else host
