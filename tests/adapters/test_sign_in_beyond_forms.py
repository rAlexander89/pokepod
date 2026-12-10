"""#117 D6: QA signs in to apps whose sign-in is not an HTML form. A JSON endpoint (read from the app's own scripts, or recorded by
the person), and a safe handoff for single sign-on, a second factor and a token QA cannot carry: Pokepod never types a password
it was not given or a code, the person signs in once in a real browser, and QA reuses that session. A fake app on a local port;
a sentinel secret must never reach a message, a flag or a note."""
import http.server
import json
import threading
import time

import pytest

from pokepod.adapters.browser import session_store
from pokepod.adapters.runner import toolbox
from pokepod.domain.execution import sign_in
from pokepod.domain.execution.app_failure import AppSessionNeeded
from pokepod.domain.workspace import app_login, app_registry

USER, PASSWORD, SESSION_TOKEN = "qa-bot@example.com", "Sup3r-secret!pw", "SESSION-S3NTINEL-0123456789"
PAGE = ('<html><body><div id="root"></div><script>async function go(email, password){await fetch("/api/auth/login", '
        '{method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ email, password })});}'
        '</script></body></html>')


class Handler(http.server.BaseHTTPRequestHandler):
    mode = "ok"  # ok | mfa | sso | token | refuse

    def reply(self, code, body="", headers=()):
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        cookie = self.headers.get("Cookie") or ""
        if self.path == "/dashboard":
            return self.reply(200, "<h1>in</h1>") if f"sid={SESSION_TOKEN}" in cookie else self.reply(302, headers=[("Location", "/login")])
        if self.path == "/sso-start":
            return self.reply(302, headers=[("Location", "https://idp.example.test/authorize?client=1")])
        if self.path == "/":
            if Handler.mode == "sso":
                return self.reply(302, headers=[("Location", "https://idp.example.test/authorize?client=1")])
            return self.reply(200, PAGE)
        self.reply(200, PAGE)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        good = data.get("email") == USER and data.get("password") == PASSWORD
        if self.path != "/api/auth/login":
            return self.reply(404, "{}")
        if Handler.mode == "mfa" and good:
            return self.reply(401, json.dumps({"error": "mfa_required", "message": "Enter your verification code"}))
        if Handler.mode == "token" and good:
            return self.reply(200, json.dumps({"access_token": SESSION_TOKEN}), [("Content-Type", "application/json")])
        if good:
            return self.reply(200, "{}", [("Set-Cookie", f"sid={SESSION_TOKEN}; Path=/"), ("Content-Type", "application/json")])
        self.reply(401, json.dumps({"error": "bad credentials"}))

    def log_message(self, *a):
        pass


@pytest.fixture
def app():
    Handler.mode = "ok"
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def session(app, monkeypatch, tmp_path=None, **settings):
    monkeypatch.setenv("QA_USER", USER)
    monkeypatch.setenv("QA_PASS", PASSWORD)
    s = toolbox.LocalAppSession(toolbox.AppSettings(role="qa", app_name="shop", email_env="QA_USER", password_env="QA_PASS",
                                                    **settings))
    s._external = app
    return s


# --- the pure parts ---------------------------------------------------------------------------------------------------------

def test_the_json_sign_in_is_read_from_the_apps_own_script_with_field_names_only():
    found = sign_in.find_json([PAGE], "http://127.0.0.1:4412/")
    assert found.url == "http://127.0.0.1:4412/api/auth/login" and (found.user, found.password) == ("email", "password")
    axios = "axios.post('/auth/session', { username: form.user, pwd: form.pass })"
    other = sign_in.find_json([axios], "http://app.test/")
    assert (other.url, other.user, other.password) == ("http://app.test/auth/session", "username", "pwd")
    assert sign_in.find_json(["fetch('/api/items', {method:'POST', body: JSON.stringify({name})})"], "http://x/") is None
    assert sign_in.find_json(["fetch('/api/login')"], "http://x/") is None


@pytest.mark.parametrize("status,location,body,cookie,expect", [
    (200, "", "{}", True, sign_in.SIGNED_IN),
    (401, "", '{"error":"bad"}', False, sign_in.REFUSED),
    (401, "", '{"error":"mfa_required"}', False, sign_in.MFA),
    (200, "", "Enter the code from your authenticator app", False, sign_in.MFA),
    (302, "https://login.example.test/x", "", False, sign_in.SSO),
    (302, "http://localhost:3000/home", "", True, sign_in.SIGNED_IN),
    (200, "", '{"accessToken": "abc"}', False, sign_in.TOKEN_ONLY),
    (200, "", "{}", False, sign_in.REFUSED),
])
def test_a_sign_in_reply_is_judged_by_what_it_asks_for(status, location, body, cookie, expect):
    assert sign_in.judge(status, location, body, cookie, "127.0.0.1") == expect


def test_a_recorded_sign_in_is_checked_and_saved_only_when_set():
    assert app_login.clean({}) == {} and app_login.clean({"how": ""}) == {} and app_login.clean("x") == {}
    assert app_login.clean({"how": "session"})["how"] == "session"
    assert app_login.clean({"how": "json", "path": "/api/auth/login"}) == {
        "how": "json", "path": "/api/auth/login", "user_field": "email", "password_field": "password"}
    for bad in ({"how": "json", "path": "https://evil.test/login"}, {"how": "json", "path": "/../x"}, {"how": "magic"},
                {"how": "json", "path": "/a", "user_field": "bad field!"}):
        with pytest.raises(ValueError):
            app_login.clean(bad)
    plain = app_registry.app("shop", command="npm run dev")
    assert "login" not in plain
    saved = app_registry.parse([app_registry.app("shop", login={"how": "session"})])[0]
    assert saved["login"] == {"how": "session", "path": "", "user_field": "", "password_field": ""}
    told = app_registry.describe(saved, "chosen")
    assert told["sign_in"] is True and "pokepod app signin shop" in told["sign_in_how"]


# --- the saved browser session ---------------------------------------------------------------------------------------------

def state(expires=-1, domain="127.0.0.1"):
    return {"cookies": [{"name": "sid", "value": SESSION_TOKEN, "domain": domain, "path": "/", "expires": expires},
                        {"name": "other", "value": "x", "domain": "elsewhere.test", "path": "/", "expires": -1}]}


def test_a_saved_session_is_kept_where_only_the_person_can_read_it_and_matches_by_host_and_date(tmp_path):
    path = session_store.path_for(tmp_path, "shop")
    assert session_store.save(path, state()) == 2
    assert oct(path.stat().st_mode & 0o777) == "0o600" and oct(path.parent.stat().st_mode & 0o777) == "0o700"
    loaded = session_store.load(path)
    assert [c["name"] for c in session_store.cookies_for(loaded, "http://localhost:4412")] == ["sid"]  # loopback names are one machine
    assert session_store.cookies_for(loaded, "http://shop.test") == []
    assert session_store.status(loaded, "http://127.0.0.1:9") == "saved"
    assert session_store.status({"cookies": [{"name": "sid", "value": "v", "domain": "127.0.0.1", "expires": time.time() - 5}]},
                                "http://127.0.0.1:9") == "expired"
    assert session_store.summary(None)["state"] == "none" and session_store.summary(loaded)["cookies"] == 2
    assert SESSION_TOKEN not in json.dumps(session_store.summary(loaded))
    assert session_store.forget(path) and session_store.load(path) is None
    with pytest.raises(ValueError):
        session_store.path_for(tmp_path, "../x")


# --- QA signs in --------------------------------------------------------------------------------------------------------------

def test_a_json_sign_in_found_in_the_apps_script_works_and_gives_the_browser_its_cookie(app, monkeypatch):
    s = session(app, monkeypatch)
    assert s.bot_login() == {"logged_in": True}
    assert [(c["name"], c["value"]) for c in s.cookies(app)] == [("sid", SESSION_TOKEN)]


def test_a_recorded_json_endpoint_is_used_without_reading_the_page(app, monkeypatch):
    s = session(app, monkeypatch, login={"how": "json", "path": "/api/auth/login", "user_field": "email", "password_field": "password"})
    assert s.bot_login() == {"logged_in": True}


def test_a_refused_json_sign_in_says_so_and_never_names_the_password(app, monkeypatch):
    monkeypatch.setenv("QA_PASS", "wrong-password")
    s = session(app, monkeypatch)
    monkeypatch.setenv("QA_PASS", "wrong-password")
    with pytest.raises(PermissionError) as e:
        s.bot_login()
    assert "refused" in str(e.value) and "wrong-password" not in str(e.value) and PASSWORD not in str(e.value)


def test_a_second_factor_is_the_persons_and_the_message_says_what_to_do(app, monkeypatch):
    Handler.mode = "mfa"
    with pytest.raises(AppSessionNeeded) as e:
        session(app, monkeypatch).bot_login()
    assert e.value.why == "mfa" and "pokepod app signin shop" in e.value.fix and "never types your password or a code" in e.value.fix
    assert PASSWORD not in str(e.value) and USER not in str(e.value)


def test_a_sign_in_that_lives_on_another_site_is_the_persons(app, monkeypatch):
    Handler.mode = "sso"
    with pytest.raises(AppSessionNeeded) as e:
        session(app, monkeypatch).bot_login()
    assert e.value.why == "sso" and e.value.host == "idp.example.test" and "idp.example.test" in e.value.summary


def test_a_token_with_no_cookie_cannot_be_carried_and_is_said_plainly(app, monkeypatch):
    Handler.mode = "token"
    with pytest.raises(AppSessionNeeded) as e:
        session(app, monkeypatch).bot_login()
    assert e.value.why == "token_only" and SESSION_TOKEN not in str(e.value)


def test_a_saved_session_signs_qa_in_without_any_account(app, monkeypatch, tmp_path):
    path = session_store.path_for(tmp_path, "shop")
    session_store.save(path, state())
    s = toolbox.LocalAppSession(toolbox.AppSettings(role="qa", app_name="shop", login={"how": "session"},
                                                    session_file=str(path), route="/dashboard"))
    s._external = app
    assert s.bot_login()["logged_in"] is True
    assert [c["value"] for c in s.cookies(app)] == [SESSION_TOKEN]


def test_a_missing_session_and_an_expired_one_each_say_what_is_needed(app, tmp_path):
    none = toolbox.LocalAppSession(toolbox.AppSettings(role="qa", app_name="shop", login={"how": "session"},
                                                       session_file=str(tmp_path / "sessions" / "shop.json")))
    none._external = app
    with pytest.raises(AppSessionNeeded) as e:
        none.bot_login()
    assert e.value.why == "missing" and "no signed-in session" in e.value.summary
    path = session_store.path_for(tmp_path, "shop")
    session_store.save(path, state(expires=time.time() - 60))
    old = toolbox.LocalAppSession(toolbox.AppSettings(role="qa", app_name="shop", login={"how": "session"}, session_file=str(path)))
    old._external = app
    with pytest.raises(AppSessionNeeded) as e:
        old.bot_login()
    assert e.value.why == "expired" and "has expired" in e.value.summary


def test_a_session_the_app_no_longer_accepts_is_expired_and_nothing_half_signed_in_is_kept(app, tmp_path):
    path = session_store.path_for(tmp_path, "shop")
    session_store.save(path, {"cookies": [{"name": "sid", "value": "REVOKED-0000", "domain": "127.0.0.1", "expires": -1}]})
    s = toolbox.LocalAppSession(toolbox.AppSettings(role="qa", app_name="shop", login={"how": "session"},
                                                    session_file=str(path), route="/dashboard"))
    s._external = app
    with pytest.raises(AppSessionNeeded) as e:
        s.bot_login()
    assert e.value.why == "expired" and s.cookies.__self__._bot_jar is None


def test_an_account_that_cannot_get_past_single_sign_on_falls_back_to_the_saved_session(app, monkeypatch, tmp_path):
    Handler.mode = "sso"
    path = session_store.path_for(tmp_path, "shop")
    session_store.save(path, state())
    s = session(app, monkeypatch, session_file=str(path), route="/dashboard")
    assert s.bot_login()["logged_in"] is True


def test_the_browser_check_reports_a_session_need_so_the_gateway_can_flag_it():
    from pokepod.adapters.browser import check
    assert "session_needed" in open(check.__file__).read()
