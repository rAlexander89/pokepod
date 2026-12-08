"""One side of a browser check: render every target at every viewport against one running app, and record what went wrong.

It drives a Playwright browser, or anything shaped like one. Every request that does not go to the app is refused, the
clock is fixed and motion is off, so the two sides differ only by the change.
"""

from __future__ import annotations

import time
from pathlib import Path
from urllib.parse import urlsplit

from pokepod.domain.execution.gateway_rules import is_signup_path
from pokepod.domain.shared import browser as rules

STEP_TIMEOUT = 15_000  # ms: one click, fill or wait
GOTO_TIMEOUT = 30_000
IDLE_TIMEOUT = 8_000  # waiting for the network to go quiet; a page that never does is captured anyway
SLOW_MS = 10_000  # a request that takes longer is reported
MAX_HEIGHT = 6000  # CSS pixels of a page that are captured
MAX_WIDTH = 2000
MAX_EVENTS = 300  # per target and viewport: a page logging in a loop must not fill the disk
SCALE = 2
FIXED_TIME_MS = 1_768_478_400_000  # 2026-01-15 12:00 UTC, what both sides' pages see as "now"
LOOPBACK = ("127.0.0.1", "localhost", "::1")
# Only Date is fixed. Playwright's own clock also replaces timers, which hides an uncaught error thrown from one.
FIXED_CLOCK = """(() => { const Real = Date, at = %d;
const Fixed = function (...a) { if (!new.target) return new Real(at).toString(); return a.length ? new Real(...a) : new Real(at); };
Fixed.prototype = Real.prototype; Fixed.now = () => at; Fixed.parse = Real.parse; Fixed.UTC = Real.UTC; window.Date = Fixed; })()""" % FIXED_TIME_MS
STILL = """(() => { const add = () => { const s = document.createElement('style');
s.textContent = '*,*::before,*::after{transition:none!important;animation:none!important;scroll-behavior:auto!important;caret-color:transparent!important}';
(document.head || document.documentElement).appendChild(s); };
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', add); else add(); })()"""


class CheckTimeout(RuntimeError):
    pass


def allowed(url: str, base: str, *, any_port: bool) -> bool:
    """True for the app under test only. `any_port` is for an app with a fixed address whose services sit on other ports
    of the same host; otherwise the port must match too. The loopback names count as one host."""
    a, b = urlsplit(url), urlsplit(base)
    if a.scheme not in ("http", "https", "ws", "wss"):
        return False
    same_host = a.hostname == b.hostname or (a.hostname in LOOPBACK and b.hostname in LOOPBACK)
    port = lambda p: p.port or (443 if p.scheme in ("https", "wss") else 80)  # noqa: E731
    try:
        return same_host and (any_port or port(a) == port(b))
    except ValueError:
        return False


def shot_names(target: dict) -> list[str]:
    """The screenshots one target takes, in order: one per screenshot step, and one at the end."""
    names = [s.get("name") or f"step-{i + 1}" for i, s in enumerate(target["steps"]) if s["action"] == "screenshot"]
    if not target["steps"] or target["steps"][-1]["action"] != "screenshot":
        names.append("end" if target["steps"] else "page")
    return names


class _Recorder:
    """What one page did wrong. `step` is the step that was running when it happened."""

    def __init__(self, target: str, viewport: str):
        self.events: list[dict] = []
        self.step = "load"
        self.pending: dict = {}
        self.blocked: set = set()
        self._target = target
        self._viewport = viewport

    def add(self, category: str, kind: str, message: str, **more) -> None:
        if len(self.events) < MAX_EVENTS:
            self.events.append({"category": category, "kind": kind, "message": message, "target": self._target,
                                "viewport": self._viewport, "step": self.step, "at": int(time.time()), **more})

    def console(self, message) -> None:
        kind = message.type
        if kind not in ("error", "warning"):
            return
        text = message.text
        if text.startswith("Failed to load resource:"):
            return  # the request itself is in the network list
        where = message.location or {}
        self.add("console", kind, text, source=where.get("url", ""), line=where.get("lineNumber"))

    def page_error(self, error) -> None:
        stack = (getattr(error, "stack", "") or "").splitlines()
        source = next((line.strip().removeprefix("at ") for line in stack if "://" in line), "")
        self.add("console", "uncaught", str(getattr(error, "message", "") or error), source=source)

    def request(self, request) -> None:
        if request.resource_type not in ("eventsource", "websocket"):
            self.pending[request] = time.monotonic()

    def _took(self, request) -> int:
        started = self.pending.pop(request, None)
        return 0 if started is None else int((time.monotonic() - started) * 1000)

    def response(self, response) -> None:
        if response.status >= 400:
            request = response.request
            started = self.pending.get(request)
            took = 0 if started is None else int((time.monotonic() - started) * 1000)
            self.add("network", "http", request.url, method=request.method, status=response.status, duration_ms=took)

    def finished(self, request) -> None:
        took = self._took(request)
        if took > SLOW_MS:
            self.add("network", "slow", request.url, method=request.method, duration_ms=took)

    def failed(self, request) -> None:
        took = self._took(request)
        why = request.failure or "failed"
        if request.url in self.blocked or "ERR_ABORTED" in why:
            return  # refused by us (already listed), or cancelled by the page moving on
        self.add("network", "failed", request.url, method=request.method, duration_ms=took, source=why)

    def unfinished(self) -> None:
        for request, started in list(self.pending.items()):
            took = int((time.monotonic() - started) * 1000)
            if took > SLOW_MS:
                self.add("network", "timed out", request.url, method=request.method, duration_ms=took)


def _settle(page) -> None:
    """The network quiet and the fonts loaded, or as close as the page gets in the time allowed."""
    for wait in (lambda: page.wait_for_load_state("networkidle", timeout=IDLE_TIMEOUT),
                 lambda: page.wait_for_function("() => document.fonts.status === 'loaded'", timeout=IDLE_TIMEOUT)):
        try:
            wait()
        except Exception:
            pass
    page.wait_for_timeout(250)


def _size(page, width: int, height: int) -> tuple[int, int]:
    try:
        # wait_for_function rather than evaluate: it has a time limit, so a page stuck in a script cannot hang the check
        w, h = page.wait_for_function("() => [document.documentElement.scrollWidth, document.documentElement.scrollHeight]",
                                      timeout=STEP_TIMEOUT).json_value()
    except Exception:
        return width, height
    return min(max(int(w), width), MAX_WIDTH), min(max(int(h), height), MAX_HEIGHT)


def _do(page, step: dict, base: str) -> None:
    action = step["action"]
    if action == "goto":
        page.goto(base + step["path"], wait_until="load", timeout=GOTO_TIMEOUT)
    elif action == "click":
        page.click(step["selector"], timeout=STEP_TIMEOUT)
    elif action == "fill":
        page.fill(step["selector"], step["value"], timeout=STEP_TIMEOUT)
    elif action == "press":
        if step.get("selector"):
            page.press(step["selector"], step["key"], timeout=STEP_TIMEOUT)
        else:
            page.keyboard.press(step["key"])
    elif action == "wait_for":
        page.wait_for_selector(step["selector"], timeout=STEP_TIMEOUT)
    _settle(page)


def capture(browser, base: str, targets: list[dict], viewports: list[str], out_dir: Path, side: str, *,
            cookies=(), any_port: bool = False, mark=lambda target, viewport, step: None, deadline: float = 0) -> dict:
    """Render the targets against the app at `base`. Returns {"shots": {(target index, shot, viewport): file name},
    "events": [...], "cookies": [values seen, so the report can hide them]}. `mark` is told before each step, so the
    app's log can be matched to what was happening."""
    shots: dict = {}
    events: list[dict] = []
    seen_cookies: set[str] = set()
    for number, target in enumerate(targets):
        label = rules.target_line(target)
        for viewport in viewports:
            if deadline and time.monotonic() > deadline:
                raise CheckTimeout("the browser check ran past its time limit")
            width, height, mobile = rules.VIEWPORTS[viewport]
            recorder = _Recorder(label, viewport)
            context = browser.new_context(viewport={"width": width, "height": height}, is_mobile=mobile, has_touch=mobile,
                                          device_scale_factor=SCALE, reduced_motion="reduce", service_workers="block",
                                          locale="en-US", timezone_id="UTC", color_scheme="light")
            try:
                context.set_default_timeout(STEP_TIMEOUT)
                context.add_init_script(FIXED_CLOCK)
                context.add_init_script(STILL)
                if cookies:
                    context.add_cookies(list(cookies))

                def guard(route, request, recorder=recorder):
                    if allowed(request.url, base, any_port=any_port) and not is_signup_path(urlsplit(request.url).path):
                        route.continue_()
                        return
                    recorder.blocked.add(request.url)
                    recorder.add("network", "blocked", request.url, method=request.method)
                    route.abort()

                context.route("**/*", guard)
                context.route_web_socket("**/*", lambda ws: ws.connect_to_server()
                                         if allowed(ws.url, base, any_port=any_port) else ws.close())
                page = context.new_page()
                page.on("console", recorder.console)
                page.on("pageerror", recorder.page_error)
                page.on("request", recorder.request)
                page.on("response", recorder.response)
                page.on("requestfinished", recorder.finished)
                page.on("requestfailed", recorder.failed)
                _run_target(page, base, target, number, viewport, width, height, out_dir, side, recorder, shots, mark, label)
                recorder.unfinished()
                seen_cookies.update(c["value"] for c in context.cookies() if len(c.get("value", "")) >= 6)
            finally:
                context.close()
            events.extend(recorder.events)
    return {"shots": shots, "events": events, "cookies": sorted(seen_cookies)}


def _run_target(page, base, target, number, viewport, width, height, out_dir, side, recorder, shots, mark, label) -> None:
    names = iter(shot_names(target))

    def shoot() -> None:
        name = next(names)
        w, h = _size(page, width, height)
        file = f"{side}-t{number}-{name}-{viewport}.png"
        page.screenshot(path=str(out_dir / file), full_page=True, clip={"x": 0, "y": 0, "width": w, "height": h},
                        animations="disabled", caret="hide", timeout=GOTO_TIMEOUT)
        shots[(number, name, viewport)] = file

    steps = [{"action": "goto", "path": target["path"]}, *target["steps"]]
    for i, step in enumerate(steps):
        recorder.step = "load" if i == 0 else f"{i}. {rules.step_line(step)}"
        mark(label, viewport, recorder.step)
        try:
            if step["action"] == "screenshot":
                shoot()
            else:
                _do(page, step, base)
        except Exception as e:  # the rest of a flow depends on this step, so it stops here
            recorder.add("flow", "step failed", f"{recorder.step}: {str(e).splitlines()[0] if str(e) else type(e).__name__}")
            return
    if not target["steps"] or target["steps"][-1]["action"] != "screenshot":
        try:
            shoot()
        except Exception as e:
            recorder.add("flow", "screenshot failed", str(e).splitlines()[0] if str(e) else type(e).__name__)
