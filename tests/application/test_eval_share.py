import json
import sqlite3

import pytest

from pokepod.adapters.persistence.sqlite import evals as store_mod
from pokepod.application.execution import eval_share
from pokepod.domain.execution import evals

TOK = {"new_input": 10, "output": 5, "cache_write": 1, "cache_read": 900}


def store(runs=3):
    conn = sqlite3.connect(":memory:")
    for statement in store_mod.SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
    s = store_mod.SqliteEvals(conn)
    case = s.add_case(evals.case("Secret title", "Secret task text", "abc123", "judge", nature="bug_fix"), "typed", 1)
    for i in range(runs):
        s.add_result(evals.result(case_id=case, variant="my secret variant", model="claude-sonnet-5-5", changed_roles=["dev"],
                                  passed=bool(i % 2), tokens=TOK, seconds=3), "/secret/run/dir", 2)
    return s


class Server:
    def __init__(self, fail_post_at=None):
        self.calls, self.posts, self.fail_post_at = [], [], fail_post_at

    def register(self, endpoint):
        self.calls.append("register")
        return "id-1"

    def get_token(self, endpoint, instance):
        self.calls.append("token")
        return f"tok-{len(self.posts)}"

    def post(self, url, payload, token, instance):
        if self.fail_post_at == len(self.posts):
            raise RuntimeError("503")
        self.posts.append((url, payload, token, instance))

    def deactivate(self, endpoint, instance):
        self.calls.append("off")


def go(s, server, endpoint="https://x.test/v1/telemetry"):
    return eval_share.share(store=s, endpoint=endpoint, post=server.post, register=server.register,
                            get_token=server.get_token, deactivate=server.deactivate, now=lambda: 50.0)


def test_the_preview_is_exactly_what_is_sent_and_holds_none_of_the_words():
    s, server = store(), Server()
    shown = eval_share.preview(s)
    assert go(s, server) == 3
    assert [p for _, p, _, _ in server.posts] == shown
    text = json.dumps(shown)
    for word in ("Secret", "secret", "abc123", "run/dir", "variant"):
        assert word not in text


def test_each_share_uses_its_own_id_and_ends_it():
    s, server = store(), Server()
    go(s, server)
    assert server.calls == ["register", "token", "off"]
    assert server.posts[0][0] == "https://x.test/v1/telemetry/evals" and server.posts[0][3] == "id-1"


def test_what_was_shared_is_not_sent_again():
    s, server = store(), Server()
    assert go(s, server) == 3
    assert eval_share.preview(s) == [] and go(s, server) == 0 and len(server.posts) == 1


def test_a_big_set_goes_in_posts_of_at_most_one_hundred_with_a_token_each():
    s, server = store(runs=250), Server()
    assert go(s, server) == 250
    assert [len(p["runs"]) for _, p, _, _ in server.posts] == [100, 100, 50]
    assert len({t for _, _, t, _ in server.posts}) == 3


def test_a_failure_keeps_what_was_sent_and_leaves_the_rest_for_later():
    s, server = store(runs=150), Server(fail_post_at=1)
    with pytest.raises(evals.EvalError, match="100 run.* shared before"):
        go(s, server)
    assert "off" in server.calls  # the id still ends
    assert [len(p["runs"]) for p in eval_share.preview(s)] == [50]


def test_no_server_address_means_nothing_is_sent():
    with pytest.raises(evals.EvalError, match="nowhere to send"):
        go(store(), Server(), endpoint="")
