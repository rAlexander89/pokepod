"""Issue 105: the render check tries the next candidate on a 5xx, and 'cannot be tested locally' comes last."""
from pokepod.adapters.env import app_probe
from pokepod.domain.workspace import app_prereqs as pr


def cand(script, **more):
    return {"command": f"pnpm --filter link run {script} --port {{port}}", "name": script, "prereqs": [], **more}


def fake(outcomes):
    def prove(command, **kw):
        return outcomes[command]
    return prove


def broken(cause="cloud"):
    return {"ok": False, "state": "broken", "cause": cause, "needs": cause, "message": "HTTP 500"}


OK = {"ok": True, "state": "answered", "message": "answered", "screenshot": ""}


def test_start_returns_500_and_dev_renders_once_the_login_is_live_and_the_summary_says_both():
    found = [cand("start"), cand("dev")]
    out = app_probe.prove_candidates(found, repo=".", checks=lambda c: [],
                                     prove_one=fake({found[0]["command"]: broken(), found[1]["command"]: OK}))
    assert out["ok"] and out["worked"] == found[1]["command"] and not out["offer_untestable"]
    assert out["summary"] == "`start` does not work: needs cloud bindings; `dev` renders."


def test_a_candidate_with_an_expired_login_is_not_started_its_fix_is_reported_and_the_next_one_is_tried():
    found = [cand("dev", prereqs=[1]), cand("start")]
    expired = lambda c: [{"kind": "aws", "label": "Your AWS login for p has expired", "state": pr.MISSING,
                          "fix": "Your AWS SSO session has expired. Run `aws sso login --profile p`."}] if c["name"] == "dev" else []
    started = []
    out = app_probe.prove_candidates(found, repo=".", checks=expired,
                                     prove_one=lambda command, **kw: started.append(command) or broken())
    assert started == [found[1]["command"]]  # dev was never started
    assert not out["ok"] and out["offer_untestable"]  # every candidate and prerequisite was looked at
    assert "aws sso login --profile p" in out["summary"] and out["tried"][0]["state"] == "prerequisite"


def test_nothing_to_try_does_not_offer_cannot_be_tested_locally():
    assert not app_probe.prove_candidates([], repo=".", checks=lambda c: [])["offer_untestable"]
