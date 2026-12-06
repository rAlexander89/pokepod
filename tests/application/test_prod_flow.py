"""The promote bar's steps: the latest prod deploy as step 1 > step 2 > ... > Deployed."""
from pokepod.application.harness.release import ReleaseService
from pokepod.application.settings import RepoSettings, Settings
from pokepod.domain.delivery import deploys

RUN = {"id": "7", "name": "Deploy to prod", "sha": "a" * 40, "status": "completed", "conclusion": "success", "url": "run-url"}


def step(name, status="completed", conclusion="success"):
    return {"name": name, "status": status, "conclusion": conclusion}


def job(*steps, name="Deploy main to prod"):
    return {"id": "1", "name": name, "url": "job-url", "steps": list(steps)}


def states(flow):
    return [(s["name"], s["state"]) for s in flow["steps"]]


def test_the_steps_are_the_jobs_steps_in_order_without_the_ones_github_adds():
    flow = deploys.prod_flow(RUN, [job(step("Set up job"), step("Run actions/checkout@v4"), step("Migrate the database"),
                                       step("Deploy the Lambda"), step("Post Run actions/checkout@v4"),
                                       step("Complete job"))])
    assert states(flow) == [("Migrate the database", "success"), ("Deploy the Lambda", "success")]
    assert flow["deployed"] == "success" and not flow["running"]


def test_each_step_has_one_state_waiting_running_success_failed_or_skipped():
    flow = deploys.prod_flow({**RUN, "status": "in_progress", "conclusion": ""},
                             [job(step("a"), step("b", "in_progress", ""), step("c", "queued", ""),
                                  step("d", "pending", ""), step("e", conclusion="skipped"))])
    assert states(flow) == [("a", "success"), ("b", "running"), ("c", "waiting"), ("d", "waiting"), ("e", "skipped")]
    assert flow["running"] and flow["deployed"] == "waiting"


def test_a_failed_step_fails_the_deploy_and_stops_the_bar_refreshing():
    flow = deploys.prod_flow({**RUN, "status": "in_progress", "conclusion": ""},
                             [job(step("a"), step("b", conclusion="failure"), step("c", "queued", ""))])
    assert flow["deployed"] == "failed" and not flow["running"]
    assert states(flow)[1] == ("b", "failed")


def test_a_run_that_failed_or_was_cancelled_is_failed_even_with_no_failed_step():
    for conclusion in ("failure", "cancelled", "timed_out"):
        assert deploys.prod_flow({**RUN, "conclusion": conclusion}, [job(step("a"))])["deployed"] == "failed"


def test_a_run_with_no_jobs_yet_shows_only_deployed_waiting():
    flow = deploys.prod_flow({**RUN, "status": "queued", "conclusion": ""}, [])
    assert flow["steps"] == [] and flow["deployed"] == "waiting" and flow["running"]


def test_with_several_jobs_each_step_is_named_after_its_job():
    flow = deploys.prod_flow(RUN, [job(step("migrate"), name="db"), job(step("ship"), name="app")])
    assert [s["name"] for s in flow["steps"]] == ["db: migrate", "app: ship"]


# --- the service reads the newest run of the workflow ------------------------------------------------------------

class Forge:
    def __init__(self, runs, jobs): self._runs, self._jobs, self.calls = runs, jobs, 0
    def runs(self, repo, branch): self.calls += 1; return self._runs
    def jobs(self, repo, run_id): return self._jobs.get(run_id, [])


class Observer:
    """Notes on one ticket: the promote that pokepod started (its commit) and the workflow it used."""
    def __init__(self, workflow=None, started=("a" * 40,)): self.workflow, self.started = workflow, started
    def latest(self, key, prefix):
        if prefix == "release:workflow:":
            return f"release:workflow:{self.workflow}" if self.workflow else None
        if prefix == "prod:started:":
            return f"prod:started:{self.started[0]}" if self.started else None
        return None
    def prod_state(self, key): return None


class Queries:
    def pipeline_rows(self): return [{"key": "A-1", "stage": "deployed"}]
    def sprint_rows(self): return []


def settings(forge="github"):
    return Settings(repos=(RepoSettings("fokist", "/p", "o/r", forge),))


def service(forge, observer=None, now=lambda: 0.0, cache=None):
    return ReleaseService(queries=Queries(), workspace=None, observer=observer or Observer(), forge=forge,
                          cache=cache if cache is not None else {}, clock=now)


def test_the_flow_is_the_newest_run_of_the_prod_workflow_not_the_dev_deploy():
    forge = Forge([{**RUN, "id": "9", "name": "Build and Deploy"}, {**RUN, "id": "8"}, {**RUN, "id": "7", "url": "old"}],
                  {"8": [job(step("Migrate"))]})
    flow = service(forge).flow(settings())
    assert flow["url"] == "run-url" and states(flow) == [("Migrate", "success")]


def test_the_flow_uses_the_workflow_name_recorded_when_it_was_started():
    forge = Forge([{**RUN, "name": "Ship it", "id": "5"}, {**RUN, "id": "8"}], {"5": [job(step("go"))]})
    flow = service(forge, Observer("Ship it")).flow(settings())
    assert states(flow) == [("go", "success")]


def test_a_prod_deploy_pokepod_did_not_start_is_not_shown():
    """The run on GitHub is from a hand-started deploy of another commit; the bar is for watching a promote from here."""
    other = {**RUN, "sha": "c" * 40}
    assert service(Forge([other], {"7": [job(step("a"))]})).flow(settings()) is None
    assert service(Forge([RUN], {"7": [job(step("a"))]}), Observer(started=())).flow(settings()) is None


def test_no_prod_run_yet_is_no_flow_and_a_local_repo_has_none():
    assert service(Forge([{**RUN, "name": "Build and Deploy"}], {})).flow(settings()) is None
    assert service(Forge([RUN], {})).flow(settings("local")) is None


def test_a_running_deploy_is_cached_for_only_a_few_seconds():
    running = {**RUN, "status": "in_progress", "conclusion": ""}
    forge, t = Forge([running], {"7": [job(step("a", "in_progress", ""))]}), [0.0]
    svc = service(forge, now=lambda: t[0])
    svc.flow(settings()); svc.flow(settings())
    assert forge.calls == 1
    t[0] = 10.0
    svc.flow(settings())
    assert forge.calls == 2


def test_a_finished_deploy_is_cached_longer_and_a_new_promote_clears_the_cache():
    forge, t = Forge([RUN], {"7": [job(step("a"))]}), [0.0]
    svc = service(forge, now=lambda: t[0])
    svc.flow(settings())
    t[0] = 30.0
    svc.flow(settings())
    assert forge.calls == 1  # finished: still cached after 30s

    class Workspace:
        def remote_main_head(self): return "b" * 40

    class StartObserver(Observer):
        def start_release(self, *a): return True

    svc2 = ReleaseService(queries=Queries(), workspace=Workspace(), observer=StartObserver(),
                          forge=type("F", (Forge,), {"workflows": lambda self, repo: [
                              {"file": "deploy-prod.yml", "name": "Deploy to prod", "dispatchable": True, "takes_commit": True}]})(
                              [RUN], {"7": [job(step("a"))]}),
                          cache=svc._cache, clock=lambda: t[0])
    svc2.release(settings())
    assert not svc._cache  # the next view reads the new run


def test_only_the_step_running_now_is_running_every_step_not_started_is_waiting():
    """GitHub reports steps that have not started as `pending`; they must not be shown as running."""
    run = {**RUN, "status": "in_progress", "conclusion": ""}
    flow = deploys.prod_flow(run, [job(step("done"), *[step(f"later {i}", "pending", "") for i in range(8)])])
    assert [s["state"] for s in flow["steps"]] == ["success"] + ["waiting"] * 8
    flow = deploys.prod_flow(run, [job(step("done"), step("now", "in_progress", ""), step("next", "pending", ""))])
    assert [s["state"] for s in flow["steps"]] == ["success", "running", "waiting"]


def test_a_failed_or_timed_out_step_is_failed_and_a_cancelled_one_is_cancelled():
    for conclusion, want in (("failure", "failed"), ("timed_out", "failed"), ("cancelled", "cancelled"), ("skipped", "skipped")):
        assert deploys.step_state(step("x", conclusion=conclusion)) == want
