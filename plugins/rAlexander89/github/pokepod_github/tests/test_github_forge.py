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
