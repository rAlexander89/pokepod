"""Cmd+Enter / Ctrl+Enter submits the form around a text box (issue #39)."""
import re
import socket
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pokepod.adapters.config import workspace as cfgmod
from pokepod.entrypoints.web.app import create_app
from tests.builders import board_over, migrated, payload, sync, ticket

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = [
    ROOT / "src/pokepod/entrypoints/web/templates" / n
    for n in ("ticket.html", "runs.html", "_pr_card.html", "settings.html")
] + list((ROOT / "plugins").glob("*/*/pokepod_agents/templates/form.html"))


def forms_with_textareas(text):
    return [f for f in re.findall(r"<form\b.*?</form>", text, re.S) if "<textarea" in f]


def test_every_textarea_form_has_a_hint_or_opts_out():
    seen = 0
    for path in TEMPLATES:
        for f in forms_with_textareas(path.read_text()):
            seen += 1
            assert "data-submit-hint" in f or "data-no-shortcut" in f, f"{path.name}: {f[:90]}"
    # the flag's answer, re-run and send-back boxes are now one reply box
    assert seen >= 7 and any(p.name == "form.html" for p in TEMPLATES)


@pytest.fixture
def app(tmp_path):
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1")]))
        b.tickets.set_flag("ABC-1", "needs-human", "dev", "which endpoint?")
    cfg = tmp_path / "workflow.json"
    cfgmod.save(cfgmod.Config(), cfg)
    return create_app(config_path=cfg, db_path=db, webhook_token="t")


def test_the_script_is_in_the_page_once_and_in_the_app_shell_around_plugin_pages(app):
    c = TestClient(app)
    for url in ("/runs", "/settings", "/agents"):
        r = c.get(url)
        assert r.status_code == 200
        assert r.text.count("Cmd+Enter (macOS) or Ctrl+Enter submits") == 1
    assert "data-submit-hint" in c.get("/runs").text
    # a plugin page is its own document; the shell wraps it and brings the script along
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse
    from pokepod.entrypoints.web.app import wear_the_shell
    plug = FastAPI()
    wear_the_shell(plug)
    plug.get("/p")(lambda: HTMLResponse("<html><title>T</title><body><main><form><textarea name=x></textarea>"
                                       "<button>Save</button><span data-submit-hint></span></form></main></body></html>"))
    r = TestClient(plug).get("/p")
    assert r.text.count("Cmd+Enter (macOS) or Ctrl+Enter submits") == 1 and "<textarea" in r.text


def test_the_script_never_uses_form_submit_and_guards_repeat_and_composition(app):
    t = TestClient(app).get("/runs").text
    block = t.split("Cmd+Enter (macOS)")[1].split("</script>")[0]
    for needle in ("e.repeat", "e.isComposing", "requestSubmit", "data-no-shortcut", "preventDefault"):
        assert needle in block
    assert ".submit()" not in block


def test_discard_is_never_the_default_button_in_a_reply_form():
    f = forms_with_textareas((ROOT / "src/pokepod/entrypoints/web/templates/_pr_card.html").read_text())[0]
    assert f.index('value="post"') < f.index('value="discard"')


# ---- real browser ----

def _chromium():
    try:
        from playwright.sync_api import sync_playwright
        p = sync_playwright().start()
        b = p.chromium.launch()
        return p, b
    except Exception:
        return None


@pytest.fixture
def page(app):
    got = _chromium()
    if not got:
        pytest.skip("chromium is not available")
    p, b = got
    import uvicorn
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    ctx = b.new_context()
    ctx.route("**/unpkg.com/**", lambda r: r.abort())
    pg = ctx.new_page()
    pg.goto(f"http://127.0.0.1:{port}/runs")
    pg.evaluate("""() => {
      window.sent = [];
      window.addEventListener('submit', e => { window.sent.push(e.target.id + ':' + (e.defaultPrevented ? 'held' : 'sent')); e.preventDefault(); });
      const d = document.createElement('div');
      d.innerHTML = `
        <form id="plain" method="post"><textarea id="t1" name="x"></textarea><button id="b1">Go</button></form>
        <form id="req" method="post"><textarea id="t2" name="x" required></textarea><button>Go</button></form>
        <form id="ask" method="post" data-confirm="Sure?" data-confirm-label="Do it"><textarea id="t3" name="x"></textarea><button>Go</button></form>
        <form id="off" method="post" data-no-shortcut><textarea id="t4" name="x"></textarea><button>Go</button></form>
        <form id="busy" method="post"><textarea id="t5" name="x"></textarea><button disabled>Go</button></form>
        <form id="two" method="post"><textarea id="t6" name="x"></textarea><button name="action" value="post">Post</button><button name="action" value="discard">Discard</button></form>`;
      document.body.appendChild(d);
    }""")
    yield pg
    ctx.close(); b.close(); p.stop(); server.should_exit = True


def sent(pg):
    return pg.evaluate("window.sent")


@pytest.mark.parametrize("combo", ["Control+Enter", "Meta+Enter"])
def test_shortcut_submits_once_and_plain_enter_types_a_newline(page, combo):
    page.fill("#t1", "hello"); page.press("#t1", "Enter")
    assert page.input_value("#t1") == "hello\n" and sent(page) == []
    page.press("#t1", combo)
    assert sent(page) == ["plain:sent"]


def test_empty_required_field_shows_validity_and_does_not_submit(page):
    page.focus("#t2"); page.keyboard.press("Control+Enter")
    assert sent(page) == []
    assert page.evaluate("!document.getElementById('t2').validity.valid")


def test_confirm_form_opens_the_dialog(page):
    page.focus("#t3"); page.keyboard.press("Control+Enter")
    assert page.evaluate("document.getElementById('confirm-dialog').open") is True
    assert sent(page) == ["ask:held"]


def test_opt_out_and_disabled_button_do_not_submit(page):
    page.focus("#t4"); page.keyboard.press("Control+Enter")
    page.focus("#t5"); page.keyboard.press("Control+Enter")
    assert sent(page) == []


def test_key_repeat_and_a_second_press_in_flight_submit_once(page):
    page.focus("#t1")
    page.evaluate("document.getElementById('t1').dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', ctrlKey:true, repeat:true, bubbles:true, cancelable:true}))")
    assert sent(page) == []
    page.keyboard.press("Control+Enter"); page.keyboard.press("Control+Enter")
    assert sent(page) == ["plain:sent"]


def test_composition_is_ignored(page):
    page.focus("#t1")
    page.evaluate("document.getElementById('t1').dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', ctrlKey:true, isComposing:true, bubbles:true, cancelable:true}))")
    assert sent(page) == []


def test_the_first_button_is_the_submitter(page):
    page.evaluate("document.getElementById('two').addEventListener('submit', e => window.sub = e.submitter && e.submitter.value)")
    page.focus("#t6"); page.keyboard.press("Control+Enter")
    assert page.evaluate("window.sub") == "post"


def test_the_hint_names_the_platform_key(page):
    texts = page.evaluate("[...document.querySelectorAll('[data-submit-hint]')].map(s => s.textContent)")
    assert texts and all(t in ("Cmd+Enter to send", "Ctrl+Enter to send") for t in texts)


@pytest.mark.parametrize("combo", ["Control+Enter", "Meta+Enter"])
def test_answering_a_flag_by_keyboard_posts_once_and_clears_it(page, combo):
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
    page.goto(page.url.replace("/runs", "/sprints/ticket/ABC-1"))
    page.fill('textarea[name="answer"]', "the v2 one")
    with page.expect_navigation():
        page.press('textarea[name="answer"]', combo)
    page.wait_for_load_state()
    assert len([u for u in posts if u.endswith("/sprints/ticket/ABC-1/answer")]) == 1
    assert page.locator('textarea[name="answer"]').count() == 0


def test_a_form_swapped_in_later_gets_its_hint(page):
    page.evaluate("""() => { document.body.insertAdjacentHTML('beforeend', '<span id="late" data-submit-hint></span>');
      document.body.dispatchEvent(new CustomEvent('htmx:afterSwap', {bubbles: true})); }""")
    assert page.inner_text("#late").endswith("+Enter to send")
