"""Every failure the registry knows, rendered and walked through with only the buttons it offers.

A scratch install (its own home, never the real one) has every probe fail once: the first fix that runs does not help, the
next does, or the person does their part and presses Check again. Each failure must end resolved, and no fix is offered twice.
"""
import pytest

from pokepod.application.workspace.resolution import ResolutionService
from pokepod.bootstrap import Overrides
from pokepod.domain.workspace import resolution as res
from pokepod.domain.workspace import resolvers
from pokepod.entrypoints.web.rendering import templates
from pokepod.entrypoints.web.viewmodels import resolution as vm
from tests.builders import make_container

KINDS = resolvers.all_failures_kinds()
SAMPLE = {"expired_login": "the SSO session has expired", "no_access": "AccessDenied: role is not assigned"}


def failure(check, kind):
    return res.Failure(check, kind, SAMPLE.get(kind, f"{check} {kind} failed"), "web")


class Runner:
    def __init__(self):
        self.ran, self.fixed_after = [], 2

    def run(self, argv, timeout=0):
        self.ran.append(tuple(argv))
        return {"code": 0, "out": "ok"}

    start = run


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setenv("POKEPOD_HOME", str(tmp_path / "scratch-home"))
    return tmp_path


def service(tmp_path, f, runner, person_done):
    """A real container's service over the scratch database, whose check finds `f` until two fixes ran or the person did their part."""
    def recheck(_):
        return [] if len(runner.ran) >= runner.fixed_after or person_done["yes"] else [f]
    c = make_container(tmp_path, overrides=Overrides(resolve_runner=runner, resolve_probe=lambda argv: {"code": 1, "out": "failed"},
                                                      resolve_checks={f.check: lambda: recheck(f)}))
    return c


def render(c, f):
    card = vm.card(c, f, "/setup/machine")
    return card, templates.get_template("_resolve.html").module.resolve(card)


@pytest.mark.parametrize("check, kind", KINDS)
def test_no_dead_ends_every_failure_has_a_diagnosis_a_fix_or_a_reason_and_every_way_out(scratch, check, kind):
    c = make_container(scratch, overrides=Overrides(resolve_probe=lambda argv: {"code": 1, "out": ""}))
    card, html = render(c, failure(check, kind))
    assert card["summary"] and card["cause"] and card["confidence"]
    for words in ("Suggest a different way", "Check again", "Skip for now", "Show me the command"):
        assert words in html, (check, kind, words)
    a = card["action"]
    if a["runnable"]:
        assert ("Run this fix" in html or "Start it" in html) and a["command"] and a["touches"]
    else:
        assert a["steps"] or a["request"], "a person's part must say what to do"
        assert "Run this fix" not in html
    if a["operator"]:
        assert "Copy request" in html and a["request"]


@pytest.mark.parametrize("check, kind", KINDS)
def test_walk_through_with_every_probe_failing_once_each_failure_ends_resolved_using_only_offered_buttons(scratch, check, kind):
    f = failure(check, kind)
    runner, person = Runner(), {"yes": False}
    c = service(scratch, f, runner, person)
    svc = c.resolution()
    seen = []
    for _ in range(12):
        p = svc.proposal(f)
        a = p.action
        key = (a.kind, a.command or a.label)
        assert key not in seen, f"offered {key} twice"
        seen.append(key)
        if a.runnable:
            out = svc.run(f, confirmed=True)  # the person ticks the box a risky one shows
            if out.get("waiting"):
                out = svc.check_again(f)
        else:
            person["yes"] = True  # the person did what the steps said
            out = svc.check_again(f)
        if out["ok"]:
            break
    else:
        pytest.fail(f"{check}/{kind} never resolved: {seen}")
    assert svc.status(f) == res.RESOLVED
    assert all(not res.never(argv) for argv in runner.ran)
