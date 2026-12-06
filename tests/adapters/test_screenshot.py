import http.server
import socket
import threading

import pytest

from pokepod.adapters.runner.toolbox import AppSettings, LocalAppSession

PAGES = {
    # Fits a phone, but a 900px box forces a sideways scroll on phone-width viewports.
    "/wide": b'<html><head><meta name="viewport" content="width=device-width"></head>'
             b'<body><h1>Wide</h1><div style="width:900px;height:200px;background:#c00"></div></body></html>',
    "/fits": b'<html><head><meta name="viewport" content="width=device-width"></head>'
             b'<body><h1>Fits</h1><div style="width:300px;height:200px;background:#0a0"></div></body></html>',
}


@pytest.fixture
def running_app():
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = PAGES.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body or b"no")

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def app(running_app, tmp_path):
    session = LocalAppSession(AppSettings(role="qa", app_url=running_app, screens_dir=str(tmp_path / "shots")))
    session.start_app()
    return session


def test_screenshot_saves_a_full_length_png_per_viewport(app, tmp_path):
    out = app.screenshot_page("/fits", ["desktop", "mobile"])
    assert [s["viewport"] for s in out["screenshots"]] == ["desktop", "mobile"]
    for shot in out["screenshots"]:
        assert shot["http_status"] == 200
        assert shot["path"].startswith(str(tmp_path / "shots"))
        with open(shot["path"], "rb") as f:
            assert f.read(8) == b"\x89PNG\r\n\x1a\n"
    assert all(not s["horizontal_overflow"] for s in out["screenshots"])


def test_a_page_wider_than_the_phone_is_reported_as_scrolling_sideways(app):
    out = app.screenshot_page("/wide", ["desktop", "mobile", "narrow"])
    by = {s["viewport"]: s for s in out["screenshots"]}
    assert by["desktop"]["horizontal_overflow"] is False
    assert by["mobile"]["horizontal_overflow"] is True
    assert by["narrow"]["horizontal_overflow"] is True




def test_unknown_viewport_is_refused(app):
    with pytest.raises(ValueError, match="unknown viewport"):
        app.screenshot_page("/fits", ["watch"])


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_a_fixed_address_app_is_started_and_stopped_by_the_session(tmp_path):
    import sys
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    (tmp_path / "wt").mkdir()
    (tmp_path / "wt" / "index.html").write_text("<h1>Branch build</h1>")
    session = LocalAppSession(AppSettings(role="qa", worktree=tmp_path / "wt", screens_dir=str(tmp_path / "s"),
                                          app_url=url,
                                          app_cmd=f"{sys.executable} -m http.server {port} --bind 127.0.0.1"))
    assert session.start_app()["url"] == url
    assert "Branch build" in session.fetch_local("/index.html")["body"]
    session.stop_app()
    assert not local_app_answers(url)


def test_an_app_already_answering_at_the_fixed_address_is_borrowed_not_restarted(tmp_path):
    import sys
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    (tmp_path / "wt").mkdir()
    session = LocalAppSession(AppSettings(role="qa", worktree=tmp_path / "wt", app_url=url, app_cmd=""))
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), http.server.SimpleHTTPRequestHandler) as other:
        threading.Thread(target=other.serve_forever, daemon=True).start()
        assert session.start_app() == {"url": url, "running": "already running"}
        session.stop_app()  # a borrowed app is never stopped
        assert local_app_answers(url)
        other.shutdown()


def local_app_answers(url: str) -> bool:
    from pokepod.adapters.env import local_app
    return local_app.answers(url, timeout=1)


def test_screenshot_needs_a_running_app(tmp_path):
    session = LocalAppSession(AppSettings(role="qa", screens_dir=str(tmp_path)))
    with pytest.raises(ValueError, match="not running"):
        session.screenshot_page("/fits")
