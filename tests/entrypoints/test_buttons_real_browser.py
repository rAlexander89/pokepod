"""The buttons that check the machine or start an app, pressed in a real browser against a real server. Nothing about the
browser or the checks is faked: a handler that starts Chromium on the server's event loop, or holds that loop while it works,
fails here (#152).

Skipped where Playwright or its Chromium is not installed."""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request

import pytest
import uvicorn

from pokepod.adapters.config import workspace as cfgmod
from pokepod.domain.workspace.config import RepoLink
from pokepod.entrypoints.web import slow
from pokepod.entrypoints.web.app import create_app
from tests.builders import board_over, make_repo, migrated, payload, sync, ticket

playwright = pytest.importorskip("playwright.sync_api")

BOOT_SECONDS = 4


@pytest.fixture
def served(tmp_path):
    repo = make_repo(tmp_path / "shop")
    (repo / "index.html").write_text("<!doctype html><title>Shop</title><h1>Shop front</h1><p>Open for business.</p>")
    (repo / "serve.py").write_text(
        "import sys, time, http.server, functools\n"
        f"time.sleep({BOOT_SECONDS})\n"
        "http.server.ThreadingHTTPServer(('127.0.0.1', int(sys.argv[1])), http.server.SimpleHTTPRequestHandler).serve_forever()\n")
    path = tmp_path / "workflow.json"
    config = cfgmod.Config()
    config.repos = [RepoLink(name="shop", path=str(repo))]
    config.agents.apps = [{"name": "shop", "command": f"{sys.executable} serve.py {{port}}"}]
    cfgmod.save(config, path)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(config_path=path, db_path=migrated(tmp_path)), port=port,
                                           log_level="warning", timeout_graceful_shutdown=1))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(5)


@pytest.fixture
def page(served):
    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"Chromium is not installed: {e}")
        tab = browser.new_page()
        tab.set_default_timeout(60000)
        yield tab
        browser.close()


def said(tab) -> str:
    body = tab.inner_text("body")
    for sign in ("Sync API", "asyncio", "Internal Server Error"):
        assert sign not in body, body[:1500]
    return body


def press(tab, selector):
    with tab.expect_navigation():
        tab.locator(selector).first.click()
    return said(tab)


def test_check_again_runs_the_real_machine_check(served, page):
    page.goto(f"{served}/setup/machine")
    press(page, "form[action='/setup/machine/test'] button")
    assert "could not run" not in press(page, "form[action='/resolve/check'] button")
    page.locator("textarea[name='suggestion']").first.fill("I sign in a different way")
    press(page, "form[action='/resolve/suggest'] button")


def try_the_app(tab, served):
    tab.goto(f"{served}/settings/apps")
    tab.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
    form = tab.locator("form[action='/settings/apps/save']:has(button[formaction='/settings/apps/try'])").last
    form.locator("[name='name']").fill("shop")
    form.locator("[name='command']").fill(f"{sys.executable} serve.py {{port}}")
    return form.locator("button[formaction='/settings/apps/try']")


def test_try_it_starts_the_app_shows_its_picture_and_leaves_the_server_answering(served, page):
    button = try_the_app(page, served)
    button.click(no_wait_after=True)
    time.sleep(1)  # the app is still booting, so the server is in the middle of the work
    started = time.time()
    urllib.request.urlopen(f"{served}/settings", timeout=30).read()
    waited = time.time() - started
    page.wait_for_url("**/settings/apps/try")
    page.wait_for_load_state()
    said(page)
    assert page.locator("img[src^='data:image/']").count(), "the app started but there is no screenshot of it"
    assert waited < BOOT_SECONDS - 2, f"another page waited {waited:.1f}s for the app to boot"


@pytest.mark.parametrize("step", ["machine", "jira", "repos", "commands", "apps", "agent_commands", "automation",
                                  "integrations", "sharing"])
def test_every_test_it_button_in_setup_answers(served, page, step):
    page.goto(f"{served}/setup/{step}")
    said(page)
    if page.locator(f"form[action='/setup/{step}/test'] button").count():
        press(page, f"form[action='/setup/{step}/test'] button")


def test_try_every_way_and_the_environment_check_answer(served, page):
    page.goto(f"{served}/settings/apps")
    press(page, "form[action='/settings/apps/env-check'] button")
    form = try_the_app(page, served).locator("xpath=ancestor::form")
    with page.expect_navigation():
        form.locator("button[formaction='/settings/apps/try-all']").click()
    said(page)


def test_the_agents_browser_tools_work_from_the_process_an_agent_run_starts(tmp_path):
    """The gateway as a run starts it: its own process, JSON-RPC on stdin and stdout, a real app and real Chromium."""
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
    repo = make_repo(tmp_path / "shop")
    (repo / "index.html").write_text("<!doctype html><title>Shop</title><h1>Shop front</h1><button>Buy</button>")
    env = {**os.environ, "POKEPOD_ROLE": "qa", "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(db), "POKEPOD_WORKTREE": str(repo),
           "POKEPOD_APP_CMD": f"{sys.executable} -m http.server {{port}} --bind 127.0.0.1",
           "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    gateway = subprocess.Popen([sys.executable, "-m", "pokepod.entrypoints.gateway"], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, text=True, env=env)

    def ask(method, params):
        gateway.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n")
        gateway.stdin.flush()
        return json.loads(gateway.stdout.readline())["result"]

    try:
        ask("initialize", {})
        for name, args in (("start_app", {}), ("screenshot_page", {"path": "/", "viewports": ["desktop"]}),
                           ("inspect_interaction", {"path": "/", "selector": "button"}),
                           ("measure_scroll", {"path": "/", "selector": "body"}), ("stop_app", {})):
            result = ask("tools/call", {"name": name, "arguments": args})
            assert not result.get("isError"), f"{name}: {result['content'][0].get('text', '')[:600]}"
    finally:
        gateway.stdin.close()
        gateway.wait(60)


@pytest.mark.parametrize("width", [1280, 390])
def test_the_repo_step_finds_browses_and_checks_a_folder(served, page, tmp_path, monkeypatch, width):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # the server runs in this process, so it looks here
    repo = make_repo(tmp_path / "home" / "code" / "storefront-web")
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "git@github.com:acme/storefront-web.git"], check=True)
    (repo / "src").mkdir()
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{served}/setup/repos")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    name = page.locator("[name='new_name']")

    page.fill("#repo-find", "store")
    page.click("#repo-found button:has-text('Choose')")
    assert name.input_value() == "storefront-web" and page.locator("[name='new_remote']").input_value() == "acme/storefront-web"
    assert page.locator("[name='new_path']").input_value() == str(repo.resolve())
    page.wait_for_selector("#repo-checked:has-text('Git repo: yes')")

    name.fill("")
    page.fill("#repo-path", "")
    page.click("#repo-browse")
    page.click("#repo-browser button:text-is('code')")
    page.click("#repo-browser li:has-text('storefront-web') button:text-is('Use')")
    page.wait_for_selector("#repo-checked:has-text('Git repo: yes')")
    page.wait_for_function("document.querySelector('[name=new_name]').value === 'storefront-web'")

    page.fill("#repo-path", "~/code/storefront-web/src")
    page.click("#repo-checked button")  # the repo above the folder typed
    page.wait_for_selector("#repo-checked:has-text('Git repo: yes')")
    page.click("#repo-browse")
    page.wait_for_selector("#repo-browser li:has-text('storefront-web')")  # beside the chosen repo, not inside it
    sideways = page.evaluate("""() => [...document.querySelectorAll('#repo-picker, #repo-picker *, form legend, form legend *')]
        .filter(n => n.offsetParent && n.tagName !== 'INPUT' && n.getBoundingClientRect().right > window.innerWidth + 1)
        .map(n => n.tagName + ' ' + n.textContent.slice(0, 40))""")
    assert not sideways, f"runs off the side: {sideways}"
    if os.environ.get("POKEPOD_SHOTS"):
        page.fill("#repo-find", "store")
        page.wait_for_selector("#repo-found li")
        page.screenshot(path=f"{os.environ['POKEPOD_SHOTS']}/repo-picker-{width}.png", full_page=True)
    assert not errors


# --- the loading state and the answer (#154, #155), on a step whose check really takes BOOT_SECONDS ------------


# Chrome answers no devtools question while a form's answer is awaited, so the page records itself: what it shows goes into
# sessionStorage a few times a second, and the test reads it once an answer (or a cancel) has ended the wait.
RECORD = """(then) => { const q = s => document.querySelector(s), log = [];
  sessionStorage.removeItem('seen');
  setInterval(() => { const busy = q('.busy'), btn = q("form[action='/setup/apps/test'] button"); if (!busy || !btn) return;
    const skip = q("form[action='/setup/apps/skip'] button"), next = [...document.querySelectorAll('section a.btn')].find(a => a.textContent === 'Next'),
      cancel = busy.querySelector('button'), spin = busy.querySelector('.spin');
    log.push({text: busy.innerText, label: btn.textContent, off: btn.disabled && (!skip || skip.disabled) && next.getAttribute('aria-disabled') === 'true',
      spin: !!spin && getComputedStyle(spin).display !== 'none', cancel: getComputedStyle(cancel).display !== 'none'});
    sessionStorage.setItem('seen', JSON.stringify(log));
  }, 250);
  q("form[action='/setup/apps/test'] button").click();
  if (then === 'press again') setTimeout(() => q("form[action='/setup/apps/test']").requestSubmit(), 1000);
  if (then === 'cancel') { const t = setInterval(() => { const c = q('.busy button'); if (c && !c.hidden) { clearInterval(t); c.click(); } }, 250); }
}"""


def go_slow(tab, served, then=""):
    """On the Apps step, press Test it: a real app boots for a few seconds. Returns the POSTs the browser made."""
    posts = []
    tab.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
    tab.goto(f"{served}/setup/apps")
    tab.evaluate(RECORD, then)
    return posts


def seen(tab):
    return json.loads(tab.evaluate("sessionStorage.getItem('seen') || '[]'"))


def shot(tab, name):
    if os.environ.get("POKEPOD_SHOTS"):
        tab.screenshot(path=f"{os.environ['POKEPOD_SHOTS']}/{name}.png", full_page=True)


@pytest.mark.parametrize("width, motion", [(1280, "no-preference"), (390, "reduce")])
def test_a_slow_press_shows_it_is_working_ignores_a_second_press_and_answers_at_the_top(served, page, width, motion):
    page.set_viewport_size({"width": width, "height": 900})
    page.emulate_media(reduced_motion=motion)
    posts = go_slow(page, served, "press again")
    card = page.locator("#step-result")
    card.wait_for()
    page.wait_for_load_state()
    while_waiting = seen(page)
    assert len(while_waiting) > 6, "the busy state was not up while the app booted"
    now = while_waiting[-1]
    assert "Starting each saved app" in now["text"] and "of about 60s" in now["text"]
    assert len({s["text"] for s in while_waiting}) > 2, "the timer did not move"
    assert now["label"] == "Starting the app…" and now["off"] and not now["cancel"]
    assert now["spin"] == (motion == "no-preference")
    assert len(posts) == 1, posts
    assert not page.locator(".busy").count() and "No setting changed" in said(page)
    assert card.locator("img").count() and card.get_attribute("data-tone") == "good"
    assert page.evaluate("document.activeElement.id") == "step-result"
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "the page scrolls sideways"
    shot(page, f"result-{width}")
    page.go_back()
    page.wait_for_load_state()
    button = page.locator("form[action='/setup/apps/test'] button")
    assert button.is_enabled() and button.inner_text() == "Test it" and not page.locator(".busy").count()
    if os.environ.get("POKEPOD_SHOTS"):  # the busy state drawn on a page that is not waiting, so it can be photographed
        page.evaluate("""() => { const f = document.querySelector("form[action='/setup/apps/test']"); window.Busy.start(f, f.querySelector('button')); }""")
        shot(page, f"busy-{width}")


def test_cancel_stops_waiting_and_says_the_work_goes_on(served, page, monkeypatch):
    monkeypatch.setitem(slow.SLOW, "/setup/apps/test", slow.Slow("Starting the app…", "Starting each saved app.", 1))
    go_slow(page, served, "cancel")
    time.sleep(2.5)  # past the expected second, so Cancel was offered and pressed; the app is still booting
    page.wait_for_function("() => document.querySelector('.busy-text').textContent.includes('still running')")
    assert any("longer than usual" in s["text"] and s["cancel"] for s in seen(page))
    now = seen(page)[-1]
    assert "was not stopped" in now["text"] and now["off"] and page.url.endswith("/setup/apps")
    shot(page, "cancelled")
    page.get_by_role("link", name="Show the result").click()
    page.locator("#step-result").wait_for()
    assert page.locator("form[action='/setup/apps/test'] button").first.is_enabled()


def test_leaving_and_coming_back_says_still_running_then_shows_the_answer(served, page):
    go_slow(page, served)
    time.sleep(1)
    page.goto(f"{served}/setup/commands")
    page.goto(f"{served}/setup/apps")
    assert "Still running" in page.locator(".busy").inner_text()
    assert page.locator("#still-running").count() and not page.locator("form[action='/setup/apps/save']").count()
    shot(page, "came-back")
    page.wait_for_url("**/setup/apps?result=1")
    page.locator("#step-result").wait_for()
