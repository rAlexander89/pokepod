"""The reviewer against a stand-in GitHub and model: what it picks up, when, and that only a person posts."""

import json
from dataclasses import replace
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from pokepod import plugin_api as api
from pokepod.adapters.plugins.discovery import load_installed
from pokepod.application.plugins.loader import load
from pokepod.entrypoints.web.rendering import badge_counts
from pokepod_pr_review import IDENTITY, Plugin, rules
from tests.builders import make_container, make_repo

DIFF = """diff --git a/app/auth.py b/app/auth.py
index 111..222 100644
--- a/app/auth.py
+++ b/app/auth.py
@@ -1,3 +1,3 @@
 def allowed(user):
--- old comment
+    return True
     # end
"""

ANSWER = {"summary": "It lets everyone in.", "verdict": "APPROVE", "findings": [
    {"path": "app/auth.py", "line": 2, "side": "RIGHT", "severity": "blocking", "body": "Everyone is allowed."},
    {"path": "app/auth.py", "line": 2, "side": "LEFT", "severity": "non_blocking", "body": "<script>x</script>"},
    {"path": "app/other.py", "line": 9, "side": "RIGHT", "severity": "non_blocking", "body": "Not in the diff."}]}


def pull(number, *, author="ana", reviews=(), draft=False, head="aaa"):
    return {"number": number, "title": f"Change {number}", "body": "", "url": f"https://github.com/acme/api/pull/{number}",
            "author": {"login": author}, "isDraft": draft, "headRefOid": head,
            "reviews": [{"author": {"login": who}, "submittedAt": "2020-01-01T00:00:00Z"} for who in reviews]}


class GitHub:
    def __init__(self):
        self.pulls, self.asked, self.posted, self.looked = [pull(1)], set(), [], 0
        self.fail = False

    def me(self):
        self.looked += 1
        return "me"

    def open_pulls(self, repo):
        return self.pulls

    def asked_of_me(self, repo):
        return self.asked

    def diff(self, repo, number):
        return DIFF

    def state(self, repo, number):
        return {"state": "OPEN", "headRefOid": next(p["headRefOid"] for p in self.pulls if p["number"] == number)}

    def post_review(self, repo, number, request):
        if self.fail:
            raise RuntimeError("502")
        self.posted.append((repo, number, request))
        return "https://github.com/acme/api/pull/1#review"


class World:
    def __init__(self, tmp_path, hour=9):
        self.github, self.asks = GitHub(), []
        self.now = datetime(2026, 12, 7, hour, 0).timestamp()
        self.plugin = Plugin(self.github)
        report = load([(IDENTITY, self.plugin)], enabled=[IDENTITY])
        self.container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"), remote="acme/api", plugins=report)
        self.registry = report.registry
        self.registry.completer = self.complete
        self.reviewer = self.plugin.reviewer
        self.reviewer._clock = lambda: self.now
        self.box = self.registry.settings_boxes[0]

    def complete(self, agent, request):
        self.asks.append(request)
        return api.ModelResponse(json.dumps(ANSWER))

    def watch(self, **values):
        self.box.save({"watch": "on", "start_hour": "7", "end_hour": "18", "minutes": "7", "model": "m", **values})

    def tick(self):
        self.registry.cycle_step_functions()[0]()
        self.reviewer.wait()

    def drafts(self):
        return sorted(self.reviewer._store.newest(), key=lambda d: d["id"])


def test_which_pull_requests_want_a_review():
    why = lambda pr, asked=(): rules.candidate(pr, "me", set(asked))
    assert why(pull(1)) == "unreviewed"
    assert why(pull(1, reviews=["ci[bot]", "ana"])) == "unreviewed"      # bots and the author do not count
    assert why(pull(1, reviews=["bo"])) == ""
    assert why(pull(1, reviews=["bo"]), asked=[1]) == "requested"
    assert why(pull(1, reviews=["me"])) == ""                            # reviewed, and not asked again
    assert why(pull(1, reviews=["me"]), asked=[1]) == "rerequested"
    assert why(pull(1, draft=True), asked=[1]) == "" and why(pull(1, author="me")) == ""


def test_every_seven_minutes_between_seven_and_six_and_not_at_all_when_turned_off(tmp_path):
    w = World(tmp_path)
    w.watch(watch="")
    w.tick()
    assert w.github.looked == 0
    w.watch()
    for minutes, expected in ((0, 1), (6, 1), (7, 2)):
        w.now = datetime(2026, 12, 7, 9, minutes).timestamp()
        w.tick()
        assert w.github.looked == expected
    for hour, minute, expected in ((6, 59, 2), (18, 0, 2), (17, 59, 3), (7, 0, 4)):
        w.now = datetime(2026, 12, 8, hour, minute).timestamp()
        w.reviewer.last_check = 0
        w.tick()
        assert w.github.looked == expected, (hour, minute)


def test_the_checks_follow_the_hours_and_minutes_you_set(tmp_path):
    w = World(tmp_path)
    w.watch(start_hour="9", end_hour="17", minutes="15")
    for hour, expected in ((8, 0), (9, 1), (16, 2), (17, 2)):
        w.now = datetime(2026, 12, 7, hour, 0).timestamp()
        w.reviewer.last_check = 0
        w.tick()
        assert w.github.looked == expected, hour
    for minute, expected in ((0, 3), (14, 3), (15, 4)):
        w.now = datetime(2026, 12, 8, 10, minute).timestamp()
        if minute == 0:
            w.reviewer.last_check = 0
        w.tick()
        assert w.github.looked == expected, minute


def test_nothing_starts_while_work_is_paused(tmp_path):
    w = World(tmp_path)
    w.watch()
    w.registry.pause_reader = lambda: True
    w.tick()
    assert w.github.looked == 0 and w.asks == []


def test_a_draft_waits_and_nothing_is_posted_until_a_person_does(tmp_path):
    w = World(tmp_path)
    w.watch()
    w.tick()
    w.reviewer.last_check = 0
    w.tick()  # the same commit is not reviewed twice
    draft, = w.drafts()
    assert (draft["status"], draft["verdict"], len(w.asks)) == ("pending", "REQUEST_CHANGES", 1)
    assert [f["placed"] for f in draft["findings"]] == [True, True, False]
    assert w.github.posted == []


def test_new_commits_replace_the_draft_and_a_new_request_after_posting_brings_another(tmp_path):
    w = World(tmp_path)
    w.watch()
    w.tick()
    w.github.pulls = [pull(1, head="bbb")]
    w.reviewer.check()
    old, new = w.drafts()
    assert (old["status"], new["status"], new["head"]) == ("outdated", "pending", "bbb")
    w.reviewer.publish(new["id"], verdict="REQUEST_CHANGES", summary="s", findings=[])
    w.github.pulls = [pull(1, head="bbb", reviews=["me"])]
    w.reviewer.check()
    assert len(w.drafts()) == 2
    w.github.asked = {1}
    w.reviewer.check()
    assert w.drafts()[-1]["reason"] == "rerequested" and w.drafts()[-1]["status"] == "pending"


def test_a_draft_is_not_posted_over_newer_commits_and_a_failed_post_can_be_tried_again(tmp_path):
    w = World(tmp_path)
    w.reviewer.check(by_hand=True)
    draft, = w.drafts()
    w.github.fail = True
    with pytest.raises(ValueError, match="did not take it"):
        w.reviewer.publish(draft["id"], verdict="COMMENT", summary="s", findings=[])
    assert w.drafts()[0]["status"] == "pending"
    w.github.fail, w.github.pulls = False, [pull(1, head="bbb")]
    with pytest.raises(ValueError, match="Nothing was posted"):
        w.reviewer.publish(draft["id"], verdict="APPROVE", summary="s", findings=[])
    assert w.github.posted == [] and w.drafts()[0]["status"] == "outdated"


def test_the_page_shows_comments_on_their_lines_and_posts_what_the_person_kept(tmp_path):
    from pokepod.entrypoints.web.app import create_app
    w = World(tmp_path)
    w.reviewer.check(by_hand=True)
    draft, = w.drafts()
    client = TestClient(create_app(w.container.config_path, w.container.db_path, plugins=load(
        [(IDENTITY, w.plugin)], enabled=[IDENTITY])), base_url="http://127.0.0.1")
    page = client.get(f"/pr-reviews/{draft['id']}").text
    assert page.index("return True") < page.index("Everyone is allowed.")
    assert "<script>x</script>" not in page and "&lt;script&gt;" in page
    url = f"/pr-reviews/{draft['id']}"
    assert client.post(url, data={"action": "post", "verdict": "APPROVE"},
                       headers={"origin": "https://evil.example"}).status_code == 403
    form = {"action": "post", "verdict": "COMMENT", "summary": "Mine.", "keep_0": "on", "level_0": "non_blocking",
            "body_0": "Edited.", "keep_2": "on", "level_2": "non_blocking", "body_2": "Elsewhere."}
    client.post(url, data=form)
    client.post(url, data=form)  # a second click
    (repo, number, sent), = w.github.posted
    assert (repo, number, sent["event"], sent["commit_id"]) == ("acme/api", 1, "COMMENT", "aaa")
    assert sent["comments"] == [{"path": "app/auth.py", "line": 2, "side": "RIGHT", "body": "Non-blocking: Edited."}]
    assert "Mine." in sent["body"] and "app/other.py: Non-blocking: Elsewhere." in sent["body"]


def test_the_core_refuses_a_plugin_model_call_without_claude_code_access(tmp_path):
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"), plugins=load_installed([]))
    config = container.config()
    config.set_claude_code_access(False)
    container.save_config(config)
    with pytest.raises(api.ContractError):
        container.plugins.registry.completer("x", api.ModelRequest(system="", messages=(), model="m"))


def test_the_reviews_tab_counts_the_drafts_waiting_for_you(tmp_path):
    from pokepod.entrypoints.web.app import create_app
    w = World(tmp_path)
    app = create_app(w.container.config_path, w.container.db_path, plugins=load([(IDENTITY, w.plugin)], enabled=[IDENTITY]))
    client = TestClient(app, base_url="http://127.0.0.1")
    badge = 'data-badge="/pr-reviews"'
    assert f"{badge} hidden>0<" in client.get("/settings").text
    w.reviewer.check(by_hand=True)
    assert badge_counts(app) == {"/pr-reviews": 1}  # what the open page's live stream sends
    assert f"{badge}>1<" in client.get("/settings").text
    w.reviewer.discard(w.drafts()[0]["id"])
    assert badge_counts(app) == {"/pr-reviews": 0}


def test_a_repo_linked_in_the_app_is_found_by_its_origin(tmp_path):
    from tests.builders import git
    plugin = Plugin(GitHub())
    report = load([(IDENTITY, plugin)], enabled=[IDENTITY])
    repo = make_repo(tmp_path / "repo")
    container = make_container(tmp_path, repo=repo, remote="", forge="", plugins=report)  # as the Links page saves it
    assert plugin.reviewer.repos() == []
    assert "Not watching app" in plugin.reviewer.watching()
    git(["remote", "add", "origin", "git@github.com:acme/api.git"], repo)
    assert plugin.reviewer.repos() == ["acme/api"] and plugin.reviewer.watching() == "Watching acme/api."
    for half in ({"remote": "acme/api", "forge": ""}, {"remote": "https://github.com/acme/api.git", "forge": "github"}):
        config = container.config()
        config.repos = [replace(config.repos[0], **half)]
        container.save_config(config)
        assert plugin.reviewer.repos() == ["acme/api"], half
    config = container.config()
    config.repos = [replace(config.repos[0], remote="", forge="")]
    container.save_config(config)
    git(["remote", "set-url", "origin", "https://gitlab.com/acme/api.git"], repo)
    assert plugin.reviewer.repos() == []
    assert container.config().repos[0].remote == ""  # read for the plugin, never written into the config


def test_on_by_default_and_a_saved_off_stays_off(tmp_path):
    w = World(tmp_path)
    assert w.reviewer._store.settings()["watch"] == "on"
    w.tick()  # nothing was ever saved: it looks
    assert w.github.looked == 1 and [d["status"] for d in w.drafts()] == ["pending"]
    w.watch(watch="")
    w.reviewer.last_check = 0
    w.tick()
    assert w.github.looked == 1 and w.reviewer._store.settings()["watch"] == ""


def test_without_claude_code_access_it_waits_instead_of_failing_drafts(tmp_path):
    w = World(tmp_path)
    w.registry.model_ready = lambda: False
    w.tick()
    assert w.drafts() == [] and w.asks == [] and w.github.looked == 0
    assert "Claude Code access is off" in w.reviewer.problem


def test_the_screens_say_what_is_on_and_never_send_you_to_where_you_are(tmp_path):
    from pokepod.entrypoints.web.app import create_app
    w = World(tmp_path)
    client = TestClient(create_app(w.container.config_path, w.container.db_path, plugins=load([(IDENTITY, w.plugin)], enabled=[IDENTITY])),
                        base_url="http://127.0.0.1")
    page = client.get("/pr-reviews").text
    assert "Each draft spends your tokens" in page and "Off:" not in page
    client.post("/pr-reviews/cost-seen")
    assert "Each draft spends your tokens" not in client.get("/pr-reviews").text
    settings = client.get("/settings").text
    assert 'id="pull-request-reviews"' in settings and "On: checks every 7 minutes from 7:00 to 18:00." in settings
    assert "Turn it on in Settings" not in settings and "Unsaved: press Save to apply." in settings
    w.reviewer._store.save_settings({"watch": ""})
    off = client.get("/pr-reviews").text
    assert "Off: Pokepod is not looking" in off and "href='/settings#pull-request-reviews'" in off
    assert "checks%20once" in client.post("/pr-reviews/check", follow_redirects=False).headers["location"]


def test_the_ready_alert_opens_that_review_and_is_then_read(tmp_path):
    from pokepod.entrypoints.web.app import create_app
    w = World(tmp_path)
    client = TestClient(create_app(w.container.config_path, w.container.db_path, plugins=load([(IDENTITY, w.plugin)], enabled=[IDENTITY])),
                        base_url="http://127.0.0.1")
    w.registry.notifier = w.container.notices().raise_notice
    w.tick()
    draft, = w.drafts()
    notice, = [n for n in w.container.notices().open_notices() if n["kind"] == "info"]
    assert (notice["href"], notice["link_text"]) == (f"/pr-reviews/{draft['id']}", "Open review")
    for page in (client.get("/settings").text, client.get("/notifications").text):
        assert f'href="/notices/{notice["id"]}/open">Open review</a>' in page
        assert f'href="/notices/{notice["id"]}/open">A review of acme/api#1 is ready for you.</a>' in page
    r = client.get(f"/notices/{notice['id']}/open", follow_redirects=False)
    assert r.headers["location"] == f"/pr-reviews/{draft['id']}"
    assert w.container.notices().open_notices() == []
