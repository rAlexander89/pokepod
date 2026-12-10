"""An app's sign-in form is read from its page: where it posts, what its fields are called, what hidden value it wants back."""
from pokepod.domain.execution import login_form as lf

RAILS = '''<html><body><form action="/users/sign_in" method="post">
<input type="hidden" name="authenticity_token" value="TOKEN-abc">
<input type="email" name="user[email]" autocomplete="username"><input type="password" name="user[password]">
<input type="submit"></form></body></html>'''


def test_the_form_is_read_with_its_hidden_token_and_field_names():
    form = lf.find(RAILS, "http://127.0.0.1:3000/users/sign_in")
    assert form.action == "http://127.0.0.1:3000/users/sign_in" and form.method == "post"
    assert (form.user, form.password) == ("user[email]", "user[password]")
    assert form.data("a@b.c", "pw") == {"authenticity_token": "TOKEN-abc", "user[email]": "a@b.c", "user[password]": "pw"}


def test_shown_names_hold_no_value():
    shown = lf.find(RAILS, "http://x/y").names()
    assert shown == {"action": "/users/sign_in", "user": "user[email]", "password": "user[password]", "hidden": ["authenticity_token"]}
    assert "TOKEN-abc" not in str(shown)


def test_a_username_field_and_a_relative_action_are_resolved():
    html = '<form method="POST" action="session"><input name="csrf" type="hidden" value="9"><input name="username"><input name="pw" type="password"></form>'
    form = lf.find(html, "http://127.0.0.1:4000/account/login")
    assert form.action == "http://127.0.0.1:4000/account/session" and form.user == "username" and form.password == "pw"


def test_a_page_with_a_search_form_and_a_login_form_gives_the_login_one():
    html = '<form action="/search"><input name="q"></form><form action="/in" method="post"><input name="id"><input type="password" name="p"></form>'
    assert lf.find(html, "http://x/").action == "http://x/in"


def test_a_page_without_a_password_field_has_no_form():
    assert lf.find('<form action="/search"><input name="q"></form>', "http://x/") is None
    assert lf.find("", "http://x/") is None and lf.find("<<<not html", "http://x/") is None
    assert not lf.has_password_field("<p>hello</p>")


def test_a_redirect_elsewhere_is_a_sign_in_and_a_redirect_to_the_form_is_a_refusal():
    assert lf.succeeded(303, "/dashboard", "", False) is True
    assert lf.succeeded(302, "/login?error=1", "", True) is False
    assert lf.succeeded(302, "", "", True) is False
    assert lf.succeeded(401, "", "", True) is False


def test_a_bare_200_that_shows_the_form_again_is_a_refusal_and_one_that_does_not_is_a_sign_in():
    assert lf.succeeded(200, "", RAILS, True) is False
    assert lf.succeeded(200, "", "<h1>Welcome</h1>", True) is True
    assert lf.succeeded(200, "", "<h1>Welcome</h1>", False) is False  # nothing says a session began
