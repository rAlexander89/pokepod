"""The setup service with fake checks: failures are kept as notes, passes clear them, and only choices are saved."""
import pytest

from pokepod.application.workspace.setup import CheckResult, SetupService
from pokepod.domain.workspace import setup_steps as steps
from pokepod.domain.workspace.config import Config


def service(cfg, tests, facts=steps.Facts()):
    box = {"cfg": cfg}
    svc = SetupService(load=lambda: box["cfg"], save=lambda c: box.update(cfg=c), facts=lambda c: facts, tests=tests)
    return svc, box


def test_a_failed_check_is_kept_as_the_reason_and_a_pass_clears_it():
    cfg = Config()
    cfg.add_board("jira", "12")
    results = {"jira": CheckResult(False, "token expired")}
    svc, box = service(cfg, {"jira": lambda: results["jira"]})
    svc.check("jira")
    assert box["cfg"].setup.broken == {"jira": "token expired"}
    assert next(s for s in svc.statuses() if s.step.id == "jira").state == steps.ATTENTION
    results["jira"] = CheckResult(True)
    svc.check("jira")
    assert box["cfg"].setup.broken == {}


def test_a_check_that_cannot_run_is_a_failed_check_with_its_own_words():
    def boom():
        raise OSError("no network")
    svc, box = service(Config(), {"repos": boom})
    assert "no network" in svc.check("repos").message and not svc.check("repos").ok


def test_a_step_with_no_check_returns_nothing_and_saves_nothing():
    svc, box = service(Config(), {})
    assert svc.check("commands") is None and box["cfg"].setup.is_empty()


def test_setup_began_here_is_remembered_only_on_an_install_with_nothing_in_it():
    svc, box = service(Config(), {})
    svc.begin()
    assert box["cfg"].setup.started
    cfg = Config()
    cfg.add_board("jira", "12")
    svc, box = service(cfg, {})
    svc.begin()
    assert not box["cfg"].setup.started  # in use already: its values were its own


def test_an_unknown_step_is_refused():
    svc, _ = service(Config(), {})
    with pytest.raises(ValueError):
        svc.skip("nope")


def test_the_snapshot_says_where_to_resume_and_whether_to_notify():
    cfg = Config()
    cfg.add_board("jira", "12")
    svc, _ = service(cfg, {})
    snap = svc.snapshot()
    assert snap["resume"] == "machine" or snap["resume"] == "repos"
    assert snap["notice"] and snap["notice_text"].startswith("Finish setting up Pokepod (")
    svc.dismiss()
    assert not svc.snapshot()["notice"]
