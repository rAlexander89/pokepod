import json
import subprocess

from pokepod_github.forge import GitHub


def fake(payload, code=0):
    def run(argv, **kw):
        return subprocess.CompletedProcess(argv, code, stdout=json.dumps(payload), stderr="boom")
    return run


def pr_status(url, runner, now=None):
    """The GitHub forge's status read, through a fake `gh`."""
    return GitHub(runner=lambda argv, cwd: runner(argv, capture_output=True, text=True, check=False)).pr_status(url)


def test_open_pr_with_checks_running_is_pending():
    st = pr_status("u1", runner=fake({"state": "OPEN", "mergedAt": None, "mergeStateStatus": "UNSTABLE",
                                         "statusCheckRollup": [{"status": "IN_PROGRESS", "conclusion": ""}]}), now=lambda: 1)
    assert st["ok"] and not st["merged"] and st["checks"] == "pending"


def test_a_failed_check_is_failed():
    st = pr_status("u2", runner=fake({"state": "OPEN", "mergedAt": None,
                                         "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "FAILURE"}]}), now=lambda: 2)
    assert st["checks"] == "failed"


def test_merged_pr_reports_merged_and_passed_checks():
    st = pr_status("u3", runner=fake({"state": "MERGED", "mergedAt": "2026-11-16T20:00:00Z",
                                         "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]}), now=lambda: 3)
    assert st["merged"] and st["checks"] == "passed"


def test_gh_failure_is_reported_not_raised():
    st = pr_status("u4", runner=fake({}, code=1), now=lambda: 4)
    assert st["ok"] is False and "boom" in st["error"]


class FakeGh:
    """`gh workflow list` and `gh workflow view --yaml` over two workflows; records every call."""
    YAML = {"deploy-prod.yml": "on:\n  workflow_dispatch:\n    inputs:\n      commit:\n        required: false\n",
            "check.yml": "on:\n  push:\n"}

    def __init__(self, run_code=0):
        self.calls, self.run_code = [], run_code

    def __call__(self, argv, cwd):
        self.calls.append(argv)
        if argv[:3] == ["gh", "workflow", "list"]:
            out = json.dumps([{"name": "Deploy to prod", "path": ".github/workflows/deploy-prod.yml", "state": "active"},
                              {"name": "Checks", "path": ".github/workflows/check.yml", "state": "active"},
                              {"name": "Old", "path": ".github/workflows/old.yml", "state": "disabled_manually"}])
            return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")
        if argv[:3] == ["gh", "workflow", "view"]:
            return subprocess.CompletedProcess(argv, 0, stdout=self.YAML[argv[3]], stderr="")
        return subprocess.CompletedProcess(argv, self.run_code, stdout="", stderr="")


def test_workflows_lists_active_ones_and_which_can_be_started_by_hand():
    found = GitHub(runner=FakeGh()).workflows("o/r")
    assert found == [{"file": "deploy-prod.yml", "name": "Deploy to prod", "dispatchable": True, "takes_commit": True},
                     {"file": "check.yml", "name": "Checks", "dispatchable": False, "takes_commit": False}]


def test_dispatch_passes_the_commit_to_a_workflow_that_takes_one_and_refuses_one_that_cannot_be_started():
    gh = FakeGh()
    assert GitHub(runner=gh).dispatch("o/r", "deploy-prod.yml", "abc") is True
    assert ["gh", "workflow", "run", "deploy-prod.yml", "--repo", "o/r", "--ref", "main", "-f", "commit=abc"] in gh.calls
    assert GitHub(runner=gh).dispatch("o/r", "check.yml", "abc") is False
    assert GitHub(runner=gh).dispatch("o/r", "missing.yml", "abc") is False
    assert GitHub(runner=FakeGh(run_code=1)).dispatch("o/r", "deploy-prod.yml", "abc") is False


def test_listing_workflows_is_cached_so_a_page_load_does_not_call_gh_every_time():
    gh = FakeGh()
    forge = GitHub(runner=gh)
    first = forge.workflows("cache/repo")
    calls = len(gh.calls)
    assert forge.workflows("cache/repo") == first and len(gh.calls) == calls
    assert GitHub(runner=FakeGh()).workflows("cache/repo")  # another runner is another cache entry: no cross-talk


def test_a_failed_listing_is_not_cached():
    broken = FakeGh(run_code=0)
    broken.__class__ = type("Broken", (FakeGh,), {"__call__": lambda self, argv, cwd: subprocess.CompletedProcess(argv, 1, stdout="", stderr="no")})
    forge = GitHub(runner=broken)
    assert forge.workflows("fail/repo") == []
    forge.runner = FakeGh()
    assert forge.workflows("fail/repo")


def test_jobs_carry_their_steps_with_lowercase_states():
    payload = {"jobs": [{"databaseId": 1, "name": "deploy", "status": "COMPLETED", "conclusion": "SUCCESS", "url": "u",
                         "steps": [{"name": "Migrate", "status": "COMPLETED", "conclusion": "SUCCESS"},
                                   {"name": "Ship", "status": "IN_PROGRESS", "conclusion": ""}]}]}
    jobs = GitHub(runner=lambda argv, cwd: subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")).jobs("o/r", "5")
    assert jobs[0]["steps"] == [{"name": "Migrate", "status": "completed", "conclusion": "success"},
                                {"name": "Ship", "status": "in_progress", "conclusion": ""}]


# --- reviews ----------------------------------------------------------------------------------------------------

PR = "https://github.com/acme/app/pull/7"


def user(login, bot=False):
    return {"login": login, "type": "Bot" if bot else "User"}


REVIEWS = [
    {"id": 1, "user": user("sam"), "state": "CHANGES_REQUESTED", "body": "Please add a test", "submitted_at": "2026-12-01T10:00:00Z"},
    {"id": 2, "user": user("ana"), "state": "APPROVED", "body": "", "submitted_at": "2026-12-01T11:00:00Z"},
    {"id": 3, "user": user("sam"), "state": "COMMENTED", "body": "  ", "submitted_at": "2026-12-01T12:00:00Z"},
    {"id": 4, "user": user("me"), "state": "COMMENTED", "body": "my own words", "submitted_at": "2026-12-01T13:00:00Z"},
]
INLINE = [{"id": 11, "user": user("sam"), "body": "rename this", "path": "a.py", "line": 4, "created_at": "2026-12-01T10:00:01Z"},
          {"id": 12, "user": user("me"), "body": "done", "path": "a.py", "line": 4, "created_at": "2026-12-01T14:00:00Z"},
          {"id": 13, "user": user("codecov", bot=True), "body": "coverage fell", "path": "a.py", "line": 1,
           "created_at": "2026-12-01T10:30:00Z"}]
COMMENTS = [{"id": 21, "user": user("lee"), "body": "what about mobile?", "created_at": "2026-12-01T09:00:00Z"}]


class Gh:
    def __init__(self, reviews=REVIEWS, inline=INLINE, comments=COMMENTS, decision="CHANGES_REQUESTED", fail=()):
        self.calls, self.reviews, self.inline, self.comments = [], reviews, inline, comments
        self.decision, self.fail = decision, set(fail)

    def __call__(self, argv, cwd):
        self.calls.append(argv)
        out = ""
        if argv[:3] == ["gh", "pr", "view"]:
            out = json.dumps({"state": "OPEN", "reviewDecision": self.decision})
        elif argv[:2] == ["gh", "api"]:
            path = argv[2]
            if any(f in path for f in self.fail):
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="HTTP 404")
            out = (json.dumps({"login": "me"}) if path == "user" else
                   json.dumps(self.reviews) if path.endswith("/reviews") else
                   json.dumps(self.inline[:2]) + json.dumps(self.inline[2:]) if path.endswith("/pulls/7/comments") else
                   json.dumps(self.comments) if path.endswith("/issues/7/comments") else "{}")
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")


def test_feedback_lists_what_reviewers_said_and_leaves_out_mine_and_bots():
    fb = GitHub(runner=Gh()).pr_feedback(PR)
    assert fb["ok"] and fb["state"] == "OPEN" and fb["decision"] == "CHANGES_REQUESTED"
    assert [i["key"] for i in fb["items"]] == ["comment:21", "review:1", "inline:11"]  # oldest first
    inline = fb["items"][2]
    assert (inline["author"], inline["path"], inline["line"], inline["body"]) == ("sam", "a.py", 4, "rename this")
    assert fb["me"] == "me"


def test_approvals_count_the_people_whose_latest_review_approves():
    fb = GitHub(runner=Gh()).pr_feedback(PR)
    assert fb["approvals"] == 1 and fb["changes_requested"] == ["sam"]
    later = REVIEWS + [{"id": 5, "user": user("sam"), "state": "APPROVED", "body": "", "submitted_at": "2026-12-02T10:00:00Z"}]
    fb = GitHub(runner=Gh(reviews=later, decision="APPROVED")).pr_feedback(PR)
    assert fb["approvals"] == 2 and fb["changes_requested"] == [] and fb["decision"] == "APPROVED"


def test_a_pull_request_with_no_review_rule_has_no_decision():
    assert GitHub(runner=Gh(decision="")).pr_feedback(PR)["decision"] == ""


def test_feedback_that_cannot_be_read_is_reported_not_raised():
    assert GitHub(runner=Gh(fail=["/reviews"])).pr_feedback(PR) == {"ok": False, "error": "HTTP 404"}
    assert GitHub(runner=Gh()).pr_feedback("https://example.test/x")["ok"] is False


def test_an_inline_comment_is_answered_in_its_thread_and_the_rest_on_the_pull_request():
    gh = Gh()
    forge = GitHub(runner=gh)
    assert forge.reply_to_review(PR, "inline:11", "Done: renamed")
    assert forge.reply_to_review(PR, "review:1", "Added a test")
    assert forge.reply_to_review(PR, "comment:21", "Mobile is covered")
    posts = [(a[2], a[a.index("-f") + 1]) for a in gh.calls if "-X" in a]
    assert posts == [("repos/acme/app/pulls/7/comments/11/replies", "body=Done: renamed"),
                     ("repos/acme/app/issues/7/comments", "body=Added a test"),
                     ("repos/acme/app/issues/7/comments", "body=Mobile is covered")]


def test_a_reply_that_fails_or_names_nothing_returns_false():
    assert GitHub(runner=Gh(fail=["/replies"])).reply_to_review(PR, "inline:11", "x") is False
    assert GitHub(runner=Gh()).reply_to_review(PR, "inline:abc", "x") is False
    assert GitHub(runner=Gh()).reply_to_review("https://example.test/x", "inline:1", "x") is False


def test_a_comment_on_the_pull_request():
    gh = Gh()
    assert GitHub(runner=gh).comment_pr(PR, "Pushed a fix") is True
    assert [a[2] for a in gh.calls if "-X" in a] == ["repos/acme/app/issues/7/comments"]


def test_review_is_asked_again_of_everyone_who_reviewed_but_the_author_and_bots():
    class G(Gh):
        def __call__(self, argv, cwd):
            if argv[:3] == ["gh", "pr", "view"] and "author" in argv:
                self.calls.append(argv)
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"author": {"login": "ana"}}), stderr="")
            return super().__call__(argv, cwd)

    gh = G(reviews=REVIEWS + [{"id": 9, "user": user("ci", bot=True), "state": "COMMENTED", "body": "x", "submitted_at": "z"}])
    assert GitHub(runner=gh).rerequest_review(PR) is True
    post = next(a for a in gh.calls if "-X" in a)
    assert post[2] == "repos/acme/app/pulls/7/requested_reviewers"
    asked = [post[i + 1] for i, a in enumerate(post) if a == "-f"]
    assert asked == ["reviewers[]=sam", "reviewers[]=me"]  # ana wrote the pull request; ci is a bot


def test_nobody_to_ask_or_a_refusal_is_false():
    assert GitHub(runner=Gh(reviews=[])).rerequest_review(PR) is False
    assert GitHub(runner=Gh(fail=["/requested_reviewers"])).rerequest_review(PR) is False
    assert GitHub(runner=Gh()).rerequest_review("https://example.test/x") is False


# --- the repo's merge requirements ------------------------------------------------------------------------------------

from pokepod_github import reviews as rv  # noqa: E402


def crit(state="BLOCKED", decision="REVIEW_REQUIRED", rollup=(), rules=None, approvals=0, changes=(), draft=False):
    return rv.merge_criteria({"mergeStateStatus": state, "reviewDecision": decision, "statusCheckRollup": list(rollup),
                              "isDraft": draft}, rules or {}, approvals, list(changes))


def test_clean_means_the_repos_rules_are_met_whatever_they_are():
    for state in ("CLEAN", "HAS_HOOKS", "UNSTABLE"):
        assert crit(state)["ready"] is True and crit(state)["blockers"] == []
    assert crit("CLEAN", draft=True)["ready"] is False and "draft" in crit("CLEAN", draft=True)["blockers"][0]


def test_blockers_are_said_in_words():
    assert crit("DIRTY")["blockers"] == ["it has merge conflicts with main"]
    assert crit("BEHIND")["blockers"] == ["it is behind main"]
    assert "not finished" in crit("UNKNOWN")["blockers"][0]
    assert crit("BLOCKED", "CHANGES_REQUESTED", changes=["sam", "lee"])["blockers"] == ["changes requested by sam, lee"]
    needs = crit("BLOCKED", "REVIEW_REQUIRED", rules={"approvals": 2}, approvals=1)["blockers"]
    assert needs == ["it needs 1 more approval"]
    assert crit("BLOCKED", "REVIEW_REQUIRED", rules={"approvals": 3}, approvals=0)["blockers"] == ["it needs 3 more approvals"]


def test_failing_and_running_checks_are_named_and_a_failure_becomes_work():
    rollup = [{"name": "build", "status": "COMPLETED", "conclusion": "FAILURE", "detailsUrl": "https://ci/1"},
              {"name": "lint", "status": "IN_PROGRESS", "conclusion": ""},
              {"context": "legacy/ci", "state": "SUCCESS"}]
    c = crit("BLOCKED", "APPROVED", rollup=rollup)
    assert c["blockers"] == ["the check build failed", "the check lint is still running"]
    [item] = rv.check_items(c["checks"], "abcdef1234567890")
    assert item["key"] == "check:build:abcdef12" and item["kind"] == "check" and "https://ci/1" in item["body"]
    assert rv.check_items(crit("CLEAN", rollup=rollup)["checks"], "abc") != []  # the caller decides: it adds them only when not ready


def test_a_blocked_pull_request_with_no_other_reason_says_the_rules_are_not_met():
    assert "merge rules are not met" in crit("BLOCKED", "APPROVED")["blockers"][0]


def test_the_repos_rules_are_read_from_rulesets_and_branch_protection():
    rules = [{"type": "pull_request", "parameters": {"required_approving_review_count": 2, "required_review_thread_resolution": True}},
             {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "build"}]}}]
    protection = {"required_pull_request_reviews": {"required_approving_review_count": 1},
                  "required_status_checks": {"contexts": ["build", "test"]}}
    assert rv.policy(rules, protection) == {"approvals": 2, "checks": ["build", "test"], "threads": True}
    assert rv.policy([], {}) == {"approvals": 0, "checks": [], "threads": False}
    assert rv.policy({"message": "Not Found"}, {"message": "Forbidden"}) == {"approvals": 0, "checks": [], "threads": False}


class Merge(Gh):
    VIEW = {"state": "OPEN", "reviewDecision": "REVIEW_REQUIRED", "mergeStateStatus": "BLOCKED", "isDraft": False,
            "baseRefName": "main", "headRefOid": "abcdef1234567890",
            "statusCheckRollup": [{"name": "build", "status": "COMPLETED", "conclusion": "FAILURE", "detailsUrl": "https://ci/1"}]}

    def __call__(self, argv, cwd):
        if argv[:3] == ["gh", "pr", "view"]:
            self.calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(self.VIEW), stderr="")
        if argv[:2] == ["gh", "api"] and "/rules/branches/main" in argv[2]:
            self.calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stderr="", stdout=json.dumps(
                [{"type": "pull_request", "parameters": {"required_approving_review_count": 2}}]))
        if argv[:2] == ["gh", "api"] and "/protection" in argv[2]:
            self.calls.append(argv)
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="HTTP 403: admin rights needed")
        return super().__call__(argv, cwd)


def test_feedback_carries_the_merge_verdict_the_repos_rules_and_a_failing_check_as_an_item():
    fb = GitHub(runner=Merge()).pr_feedback(PR)
    assert fb["ok"] and fb["base"] == "main" and fb["ready"] is False and fb["merge_state"] == "BLOCKED"
    assert fb["policy"] == {"approvals": 2, "checks": [], "threads": False}   # protection was refused: the rulesets answered
    assert "the check build failed" in fb["blockers"] and "it needs 1 more approval" not in fb["blockers"]
    assert fb["items"][-1]["key"] == "check:build:abcdef12"


def test_a_pull_request_that_is_ready_adds_no_check_items_and_says_so():
    class Ready(Merge):
        VIEW = {**Merge.VIEW, "mergeStateStatus": "CLEAN", "reviewDecision": "APPROVED"}
    fb = GitHub(runner=Ready()).pr_feedback(PR)
    assert fb["ready"] is True and fb["blockers"] == [] and all(i["kind"] != "check" for i in fb["items"])
