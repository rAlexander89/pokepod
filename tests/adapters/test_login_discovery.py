"""QA signs in to an app through its own form: any path, any field names, a CSRF token, a re-rendered form on failure."""
import http.server
import threading
import urllib.parse

import pytest

from pokepod.adapters.runner import toolbox

USER, PASSWORD = "qa-bot", "Sup3r-secret!pw"
FORM = ('<form action="/auth/session" method="post"><input type="hidden" name="csrf" value="{token}">'
        '<input name="username"><input type="password" name="secret"></form>')


class Handler(http.server.BaseHTTPRequestHandler):
    token, signed_in = "t0ken", set()

    def reply(self, code, body="", headers=()):
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        if self.path == "/signin":
            return self.reply(200, FORM.format(token=Handler.token), [("Set-Cookie", "csrf=1; Path=/")])
        if self.path == "/" and "sid=ok" not in (self.headers.get("Cookie") or ""):
            return self.reply(302, headers=[("Location", "/signin")])
        self.reply(200, "<h1>home</h1>")

    def do_POST(self):
        form = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        if self.path == "/auth/session" and form.get("csrf") == [Handler.token] and form.get("username") == [USER] \
                and form.get("secret") == [PASSWORD]:
            return self.reply(302, headers=[("Location", "/home"), ("Set-Cookie", "sid=ok; Path=/")])
        self.reply(200, FORM.format(token=Handler.token))  # a refusal is the form again, with a polite 200

    def log_message(self, *a):
        pass


@pytest.fixture
def app():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def session(app, monkeypatch, password=PASSWORD):
    monkeypatch.setenv("QA_USER", USER)
    monkeypatch.setenv("QA_PASS", password)
    s = toolbox.LocalAppSession(toolbox.AppSettings(role="qa", app_name="shop", email_env="QA_USER", password_env="QA_PASS"))
    s._external = app
    return s


def test_it_signs_in_through_the_form_the_app_shows_with_its_token_and_field_names(app, monkeypatch):
    s = session(app, monkeypatch)
    assert s.bot_login() == {"logged_in": True}
    assert any(c.name == "sid" for c in s._bot_jar)


def test_a_wrong_password_is_a_refusal_even_though_the_app_answers_200(app, monkeypatch):
    s = session(app, monkeypatch, password="not-it-at-all")
    with pytest.raises(PermissionError) as e:
        s.bot_login()
    assert "refused" in str(e.value) and "not-it-at-all" not in str(e.value) and USER not in str(e.value)


def test_a_form_that_posts_to_another_site_is_not_signed_in_to(monkeypatch):
    html = '<form action="https://sso.example.com/login" method="post"><input name="u"><input type="password" name="p"></form>'

    class Elsewhere(toolbox.LocalAppSession):
        def _get_page(self, url):
            return 200, "", html

    monkeypatch.setenv("QA_USER", USER)
    monkeypatch.setenv("QA_PASS", PASSWORD)
    s = Elsewhere(toolbox.AppSettings(role="qa", app_name="shop", email_env="QA_USER", password_env="QA_PASS"))
    s._external = "http://127.0.0.1:9"
    with pytest.raises(PermissionError, match="another site"):
        s.bot_login()
