"""The setup forms as a new person fills them, in a real browser against a real server: a folder is enough to link a repo,
a refused save keeps what was typed and says why beside the form, and each page has one obvious next press."""
import socket
import threading
import time

import pytest
import uvicorn

from pokepod.adapters.config import workspace as cfgmod
from pokepod.entrypoints.web.app import create_app
from tests.builders import make_repo, migrated
from tests.entrypoints.test_buttons_real_browser import page, press  # noqa: F401

pytest.importorskip("playwright.sync_api")


@pytest.fixture
def served(tmp_path):
    make_repo(tmp_path / "shop")
    path = tmp_path / "workflow.json"
    cfgmod.save(cfgmod.Config(), path)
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


SAVE_REPO = "form[action='/setup/repos/save'] button.primary"


def test_a_typed_folder_is_enough_to_link_a_repo(served, page, tmp_path):
    page.goto(f"{served}/setup/repos")
    assert not page.locator("form[action='/setup/repos/test']").count(), "nothing to test before a repo is linked"
    page.fill("[name=new_path]", str(tmp_path / "shop"))
    page.select_option("[name=new_forge]", "local")
    body = press(page, SAVE_REPO)
    assert "Saved." in body and "shop" in page.inner_text("#step-result")
    assert page.locator("form[action='/setup/repos/save'] fieldset legend").first.inner_text().startswith("shop")


def test_a_refused_repo_keeps_what_was_typed(served, page):
    page.goto(f"{served}/setup/repos")
    page.fill("[name=new_path]", "~/no/such/folder")
    page.fill("[name=new_name]", "shop")
    page.select_option("[name=new_forge]", "local")
    press(page, SAVE_REPO)
    assert page.locator("section.panel #save-error").is_visible()
    assert page.input_value("[name=new_path]") == "~/no/such/folder"
    assert page.input_value("[name=new_name]") == "shop"
    assert page.input_value("[name=new_forge]") == "local"


def test_a_wrong_board_is_explained_beside_the_field(served, page):
    page.goto(f"{served}/setup/jira")
    assert not page.locator("form[action='/setup/jira/test']").count()
    page.fill("[name=ref]", "my board")
    press(page, "form[action='/setup/jira/save'] button")
    said = page.inner_text("section.panel #save-error")
    assert "copy the address" in said and "ref must be" not in said
    assert page.input_value("[name=ref]") == "my board"


def test_phone_width_never_scrolls_sideways(served, page):
    page.set_viewport_size({"width": 390, "height": 800})
    for step in ("machine", "jira", "repos", "commands", "apps", "agent_commands", "automation", "integrations", "sharing", "summary"):
        page.goto(f"{served}/setup/{step}")
        assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0, step
    assert page.locator("#finish button").count() == 1
    assert not page.locator("#step-result button").count(), "Finish is the one button that goes on from the summary"


def test_typing_a_folder_fills_its_name_and_never_over_what_was_typed(served, page, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))  # the folder check looks inside the home folder only
    page.goto(f"{served}/setup/repos")
    page.fill("[name=new_path]", "~/shop")
    page.wait_for_function("() => document.querySelector('[name=new_name]').value === 'shop'")
    page.fill("[name=new_name]", "storefront")
    with page.expect_response(lambda r: "/setup/repos/check" in r.url):
        page.fill("[name=new_path]", "~/shop/")
    page.wait_for_timeout(200)
    assert page.input_value("[name=new_name]") == "storefront"
