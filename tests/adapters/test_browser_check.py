"""The browser check: capture with a fake browser, and the whole thing with a real one against a tiny app on two commits."""

import json
import socket
import struct
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from pokepod.adapters.browser import capture as capturing
from pokepod.adapters.browser.check import BrowserCheck, NoBrowser, launch_chromium
from pokepod.adapters.runner.output_files import RunOutputFiles
from pokepod.adapters.runner.toolbox import AppSettings, LocalAppSession, WorktreeToolbox
from pokepod.domain.shared import browser
from tests import browser_app
from tests.builders import git

SECRETS = ("FAKESECRET1234567890", "COOKIEVALUE-abcdef123456", "hunter2hunter2")


# --- a fake browser -----------------------------------------------------------------------------

class Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Request:
    def __init__(self, url, method="GET", failure=None):
        self.url, self.method, self.failure, self.resource_type = url, method, failure, "fetch"


class FakePage:
    def __init__(self, site):
        self.site, self.handlers, self.keyboard = site, {}, Obj(press=lambda key: None)

    def on(self, event, handler):
        self.handlers[event] = handler

    def goto(self, url, **kw):
        self.url = url
        self.site(self, url)

    def click(self, selector, **kw):
        if selector == "#missing":
            raise TimeoutError("Timeout 15000ms exceeded\nwaiting for #missing")

    fill = press = wait_for_selector = lambda self, *a, **k: None

    def wait_for_load_state(self, *a, **k):
        pass

    def wait_for_timeout(self, ms):
        pass

    def wait_for_function(self, script, **kw):
        return Obj(json_value=lambda: [800, 900])

    def screenshot(self, path, **kw):
        Path(path).write_bytes(b"png")


class FakeContext:
    def __init__(self, site, made):
        self.site, self.routes, self.closed = site, [], False
        made.append(self)

    def route(self, pattern, handler):
        self.routes.append(handler)

    set_default_timeout = add_init_script = add_cookies = route_web_socket = lambda self, *a, **k: None

    def new_page(self):
        return FakePage(self.site)

    def cookies(self):
        return [{"name": "sid", "value": "COOKIEVALUE-abcdef123456"}]

    def close(self):
        self.closed = True


class FakeBrowser:
    def __init__(self, site=lambda page, url: None):
        self.site, self.contexts, self.options = site, [], []

    def new_context(self, **kw):
        self.options.append(kw)
        return FakeContext(self.site, self.contexts)


def noisy(page, url):
    """A page that does one of everything wrong."""
    base = url.rsplit("/", 1)[0]
    page.handlers["console"](Obj(type="error", text="boom", location={"url": base + "/a.js", "lineNumber": 3}))
    page.handlers["console"](Obj(type="warning", text="deprecated", location={}))
    page.handlers["console"](Obj(type="log", text="hello", location={}))
    page.handlers["console"](Obj(type="error", text="Failed to load resource: 404", location={}))
    page.handlers["pageerror"](Obj(message="x is undefined", stack="TypeError\n    at http://127.0.0.1:1/a.js:9:1"))
    missing = Request(base + "/nope")
    page.handlers["request"](missing)
    page.handlers["response"](Obj(status=404, request=missing))
    page.handlers["requestfinished"](missing)
    page.handlers["requestfailed"](Request(base + "/reset", "POST", "net::ERR_CONNECTION_RESET"))


def test_capture_records_each_kind_of_error_with_the_step_that_was_running(tmp_path):
    made = FakeBrowser(noisy)
    got = capturing.capture(made, "http://127.0.0.1:1", browser.targets([
        {"path": "/", "steps": [{"action": "screenshot", "name": "one"}, {"action": "click", "selector": "#missing"}]}]),
        ["desktop", "mobile"], tmp_path, "after")
    kinds = {(e["category"], e["kind"]) for e in got["events"]}
    assert kinds == {("console", "error"), ("console", "warning"), ("console", "uncaught"), ("network", "http"),
                     ("network", "failed"), ("flow", "step failed")}
    assert [e["message"] for e in got["events"] if e["category"] == "console" and e["kind"] == "error"] == ["boom"] * 2
    failed = next(e for e in got["events"] if e["category"] == "flow")
    assert failed["step"] == "2. click #missing" and "#missing" in failed["message"]
    assert (tmp_path / "after-t0-one-desktop.png").exists() and (0, "end", "desktop") not in got["shots"]
    assert all(c.closed for c in made.contexts) and got["cookies"] == ["COOKIEVALUE-abcdef123456"]
    assert made.options[0]["device_scale_factor"] == 2 and made.options[0]["reduced_motion"] == "reduce"
    assert made.options[1]["is_mobile"] is True


def test_requests_that_do_not_go_to_the_app_are_refused(tmp_path):
    made = FakeBrowser()
    capturing.capture(made, "http://127.0.0.1:5000", browser.targets(["/"]), ["desktop"], tmp_path, "after")
    guard, done = made.contexts[0].routes[0], []
    for url in ("http://127.0.0.1:5000/a", "http://localhost:5000/a", "http://127.0.0.1:5001/a",
                "https://cdn.example.com/x.js", "http://127.0.0.1:5000/register"):
        guard(Obj(continue_=lambda: done.append("ok"), abort=lambda: done.append("no")), Request(url))
    assert done == ["ok", "ok", "no", "no", "no"]
    assert capturing.allowed("http://127.0.0.1:8091/api", "http://127.0.0.1:3002", any_port=True)
    assert not capturing.allowed("http://other.test:3002/", "http://127.0.0.1:3002", any_port=True)


# --- the lifecycle ------------------------------------------------------------------------------

class FakeApp:
    log = []

    def __init__(self, checkout, fail_on=None):
        self.checkout, self.fail_on, self.app_pid, self.log_path = Path(checkout), fail_on, None, ""

    def start_app(self):
        self.log.append(("start", self.checkout.name))
        if self.fail_on and self.fail_on(self.checkout):
            raise RuntimeError("the app exited during startup (code 1)")
        return {"url": "http://127.0.0.1:1"}

    def cookies(self, url):
        return []

    def stop_app(self):
        self.log.append(("stop", self.checkout.name))


def run_check(tmp_path, *, fail_on=None, site=lambda p, u: None, **kw):
    FakeApp.log = []
    repo = browser_app.make(tmp_path / "repo")
    closed = []
    options = dict(launch=lambda: (FakeBrowser(site), lambda: closed.append(True)),
                   differ=lambda b: Obj(compare=lambda one, two: (0.0, b"diff")))
    options.update(kw)
    checker = BrowserCheck(worktree=repo, key="ABC-1", base_root=tmp_path / "base",
                           make_app=lambda c: FakeApp(c, fail_on), **options)
    report = checker.run(targets=browser.targets(["/"]), viewports=["desktop"], out_dir=tmp_path / "out",
                         base=("main", git(["rev-parse", "main"], repo)), head=("pp-ABC-1", git(["rev-parse", "HEAD"], repo)))
    return report, repo, closed


def left_over(tmp_path, repo):
    base = tmp_path / "base"
    return (list(base.iterdir()) if base.exists() else []), git(["worktree", "list"], repo).count("\n")


def test_the_base_runs_first_then_the_branch_and_everything_is_removed(tmp_path):
    report, repo, closed = run_check(tmp_path)
    assert report["status"] == "ok" and closed == [True]
    assert [w for w, _ in FakeApp.log] == ["start", "stop", "start", "stop"]
    assert FakeApp.log[0][1].startswith("ABC-1-") and FakeApp.log[2][1] == "repo"
    assert left_over(tmp_path, repo) == ([], 0)
    assert report["summary"] == "no new errors, no visual change"
    assert json.loads((tmp_path / "out" / "report.json").read_text())["id"] == report["id"]


@pytest.mark.parametrize("which,status", [("base", "no_base"), ("branch", "failed")])
def test_an_app_that_will_not_start_still_leaves_nothing_behind(tmp_path, which, status):
    report, repo, closed = run_check(tmp_path, fail_on=lambda c: c.name.startswith("ABC-1-") == (which == "base"))
    assert report["status"] == status and "exited during startup" in report["message"]
    assert left_over(tmp_path, repo) == ([], 0) and closed == [True]
    assert [w for w, _ in FakeApp.log].count("stop") == [w for w, _ in FakeApp.log].count("start")
    if which == "base":
        assert report["targets"][0]["shots"][0]["before"] is None and report["targets"][0]["shots"][0]["after"]


def test_a_check_past_its_time_limit_cleans_up(tmp_path):
    report, repo, closed = run_check(tmp_path, time_limit=-1)
    assert report["status"] == "failed" and "time limit" in report["message"]
    assert left_over(tmp_path, repo) == ([], 0) and closed == [True]


def test_a_base_worktree_a_killed_check_left_is_swept_away(tmp_path):
    report, repo, _ = run_check(tmp_path)
    stale = tmp_path / "base" / "ABC-1-0123abcd"
    git(["worktree", "add", "--detach", str(stale), "main"], repo)
    (tmp_path / "base" / "ABC-2-0123abcd").mkdir()
    checker = BrowserCheck(worktree=repo, key="ABC-1", base_root=tmp_path / "base", make_app=FakeApp,
                           launch=lambda: (FakeBrowser(), lambda: None),
                           differ=lambda b: Obj(compare=lambda one, two: (0.0, b"d")))
    checker.run(targets=browser.targets(["/"]), viewports=["desktop"], out_dir=tmp_path / "out", base=("main", "main"),
                head=("pp-ABC-1", "x"))
    assert [p.name for p in (tmp_path / "base").iterdir()] == ["ABC-2-0123abcd"]


def test_a_missing_browser_is_said_with_the_install_command_and_no_app_is_started(tmp_path):
    def launch():
        raise NoBrowser("the headless browser could not start; install it with: python -m playwright install chromium")

    report, repo, _ = run_check(tmp_path, launch=launch)
    assert report["status"] == "unavailable" and "playwright install chromium" in report["message"]
    assert FakeApp.log == [] and left_over(tmp_path, repo) == ([], 0)


# --- with a real browser ------------------------------------------------------------------------

def real_check(tmp_path, branch=None, broken_api=False, targets=("/",), viewports=("desktop", "mobile")):
    repo = browser_app.make(tmp_path / "repo", branch, broken_api=broken_api)
    app = LocalAppSession(AppSettings(role="qa", worktree=repo, app_cmd=browser_app.command()))
    tools = WorktreeToolbox(worktree=repo, key="ABC-1")
    out = tmp_path / "runs" / "runs" / "ABC-1" / "qa-100" / "browser"
    report = app.browser_check(key="ABC-1", targets=browser.targets(list(targets)), viewports=list(viewports),
                               base=tools.compare_base(), head=("pp-ABC-1", tools.head()), out_dir=str(out),
                               base_root=str(tmp_path / "base"))
    assert list((tmp_path / "base").iterdir()) == []
    return report, out


def png_chunks(data: bytes) -> set[bytes]:
    at, kinds = 8, set()
    while at < len(data):
        size = struct.unpack(">I", data[at:at + 4])[0]
        kinds.add(data[at + 4:at + 8])
        at += 12 + size
    return kinds


def test_one_of_each_error_before_after_diff_and_no_secret_anywhere(tmp_path):
    report, out = real_check(tmp_path, browser_app.BROKEN, broken_api=True)
    assert report["status"] == "ok", report["message"]
    new = [(e["category"], e["kind"], e.get("status")) for e in report["errors"] if e["state"] == "new"]
    assert sorted(new, key=str) == sorted([("console", "error", None), ("console", "uncaught", None),
                                           ("network", "http", 404), ("network", "http", 500), ("server", "log", None)], key=str)
    shots = report["targets"][0]["shots"]
    assert [s["viewport"] for s in shots] == ["desktop", "mobile"]
    for s in shots:
        assert s["changed"] and s["pct"] > 1
        for side in ("before", "after", "diff"):
            data = (out / s[side]).read_bytes()
            assert data.startswith(b"\x89PNG") and not png_chunks(data) & {b"tEXt", b"iTXt", b"zTXt", b"eXIf"}
    for file in out.iterdir():
        for secret in SECRETS:
            assert secret.encode() not in file.read_bytes(), (file.name, secret)
    assert "database exploded" in (out / "server-after.log").read_text()


def test_a_back_end_only_change_is_no_visual_change_and_flows_run(tmp_path):
    report, _ = real_check(tmp_path, targets=["/", {"path": "/", "steps": [
        {"action": "click", "selector": "#open"}, {"action": "wait_for", "selector": "#dialog.open"}]}])
    assert report["summary"] == "no new errors, no visual change", report
    assert all(s["pct"] == 0 for t in report["targets"] for s in t["shots"])
    assert report["errors"] == []


def test_nothing_leaves_this_machine_not_even_by_redirect():
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://192.0.2.1/leak")
            self.end_headers()

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    made, close = launch_chromium()
    try:
        page = made.new_page()
        with pytest.raises(Exception, match="PROXY|TUNNEL"):
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/", timeout=10000)
    finally:
        close()
        server.shutdown()
        server.server_close()


def test_the_base_is_where_the_branch_left_main_or_the_last_approved_commit(tmp_path):
    repo = browser_app.make(tmp_path / "repo")
    tools = WorktreeToolbox(worktree=repo, key="ABC-1")
    fork = git(["rev-parse", "main"], repo)
    assert tools.compare_base() == ("main", fork) == tools.compare_base(approved=tools.head())
    first = tools.head()
    (repo / "style.css").write_text("a{}")
    assert tools.changed_files() == ["notes.txt"] and tools.uncommitted()  # the page is the same; the css is not committed
    git(["add", "-A"], repo)
    git(["commit", "-q", "-m", "ABC-1: more"], repo)
    assert tools.compare_base(approved=first) == ("last approved", first)
    assert tools.compare_base(approved="0" * 40) == ("main", fork)


def test_the_same_fixed_port_serves_the_base_then_the_branch(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    repo = browser_app.make(tmp_path / "repo", browser_app.BROKEN)
    app = LocalAppSession(AppSettings(role="qa", worktree=repo, app_cmd=browser_app.command(), app_port=port))
    tools = WorktreeToolbox(worktree=repo, key="ABC-1")
    report = app.browser_check(key="ABC-1", targets=browser.targets(["/"]), viewports=["narrow"], base=tools.compare_base(),
                               head=("pp-ABC-1", tools.head()), out_dir=str(tmp_path / "out"), base_root=str(tmp_path / "b"))
    assert report["status"] == "ok", report["message"]
    assert report["targets"][0]["shots"][0]["changed"]
    with socket.socket() as s:
        assert s.connect_ex(("127.0.0.1", port)) != 0


# --- serving the files --------------------------------------------------------------------------

def test_only_a_checks_own_files_can_be_read_and_links_do_not_escape(tmp_path):
    folder = tmp_path / "runs" / "ABC-1" / "qa-100"
    out = folder / "browser"
    out.mkdir(parents=True)
    (folder / "gateway.json").write_text("secret")
    (out / "report.json").write_text('{"id": "a"}')
    (out / "after-t0-page-desktop.png").write_bytes(b"png")
    (out / "before-t0-page-desktop.png").symlink_to(folder / "gateway.json")
    (out / "other.txt").write_text("x")
    files = RunOutputFiles(tmp_path)
    assert files.browser_file("ABC-1", "qa-100", "after-t0-page-desktop.png")
    for name in ("before-t0-page-desktop.png", "../gateway.json", "gateway.json", "other.txt", "..", ""):
        assert files.browser_file("ABC-1", "qa-100", name) is None, name
    assert files.browser_file("../ABC-1", "qa-100", "report.json") is None
    assert files.browser_file("ABC-1", "..", "report.json") is None
    names = zipfile.ZipFile(BytesIO(files.browser_bundle("ABC-1", "qa-100"))).namelist()
    assert names == ["after-t0-page-desktop.png", "report.json"]
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "report.json").write_text("{}")
    other = tmp_path / "runs" / "ABC-1" / "qa-200"
    other.mkdir()
    (other / "browser").symlink_to(tmp_path / "elsewhere")
    assert files.browser_file("ABC-1", "qa-200", "report.json") is None and files.browser_bundle("ABC-1", "qa-200") is None


def test_a_pokeruns_files_are_not_listed_as_an_agent_run(tmp_path):
    (tmp_path / "runs" / "ABC-1" / "pokerun-100" / "browser").mkdir(parents=True)
    (tmp_path / "runs" / "ABC-1" / "qa-100").mkdir()
    assert [r.run_id for r in RunOutputFiles(tmp_path).runs("ABC-1")] == ["qa-100"]
