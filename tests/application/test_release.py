"""Promoting main to prod: the repo's deploy-prod.yml, for GitHub's main, with no sprint condition."""
import pytest

from pokepod.application.harness.release import ReleaseRefused, ReleaseService
from pokepod.application.settings import RepoSettings, Settings

SHA = "b" * 40
DEPLOY = {"file": "deploy-prod.yml", "name": "Deploy to prod", "dispatchable": True, "takes_commit": True}


class Queries:
    def __init__(self, sprints=(), rows=()): self.sprints, self.rows = list(sprints), list(rows)
    def sprint_rows(self): return self.sprints
    def pipeline_rows(self): return self.rows


class Observer:
    def __init__(self, states=None): self.states, self.started = states or {}, []
    def prod_state(self, key): return self.states.get(key)
    def latest(self, key, prefix): return None
    def start_release(self, keys, repo, file, name, sha):
        self.started.append((keys, repo, file, name, sha)); return True


class Workspace:
    def __init__(self, head=SHA): self.head = head
    def remote_main_head(self): return self.head


class Forge:
    def __init__(self, found): self.found = found
    def workflows(self, repo): return self.found


def sprint(id, state="closed", tickets=(("A-1", "deployed"),), name=None):
    return {"id": id, "name": name or f"Sprint {id}", "state": state, "start_date": None, "end_date": None,
            "complete_date": None, "tickets": [{"key": k, "stage": st} for k, st in tickets]}


def prow(key, stage="deployed"):
    return {"key": key, "stage": stage, "summary": "", "flags": [], "sort_order": 0, "sprint_state": None}


def settings(forge="github"):
    return Settings(repos=(RepoSettings("fokist", "/p", "o/r", forge),))


def service(sprints=(), rows=(), found=(DEPLOY,), observer=None, workspace=None):
    observer = observer or Observer()
    return ReleaseService(queries=Queries(sprints, rows), workspace=workspace or Workspace(), observer=observer,
                          forge=Forge(list(found))), observer


def test_main_cannot_be_promoted_while_a_sprint_is_active():
    svc, observer = service([sprint("2", "active", (("A-1", "deployed"),)), sprint("1", "closed")])
    st = svc.promote_status(settings())
    assert st.state == "blocked" and "Sprint 2" in st.reason and "Close" in st.reason
    with pytest.raises(ReleaseRefused, match="Sprint 2"):
        svc.release(settings())
    assert observer.started == []


def test_main_can_be_promoted_once_no_sprint_is_active_even_with_a_future_sprint_waiting():
    svc, observer = service([sprint("3", "future", ()), sprint("2", "closed", (("A-1", "deployed"),))],
                            rows=[prow("A-1")])
    assert svc.promote_status(settings()).state == "ready"
    assert svc.release(settings()) == SHA
    assert observer.started == [(["A-1"], "o/r", "deploy-prod.yml", "Deploy to prod", SHA)]


def test_main_can_be_promoted_when_there_are_no_sprints_at_all():
    assert service()[0].promote_status(settings()).state == "ready"


def test_the_deploy_is_noted_on_every_ticket_that_is_done_on_dev():
    svc, observer = service(rows=[prow("A-1"), prow("A-2", "in_dev"), prow("A-3")])
    svc.release(settings())
    assert observer.started[0][0] == ["A-1", "A-3"]


def test_a_repo_without_deploy_prod_yml_is_told_to_add_it():
    other = {"file": "infra-aws.yml", "name": "Infra (AWS)", "dispatchable": True, "takes_commit": False}
    st = service(found=[other])[0].promote_status(settings())
    assert st.state == "blocked" and "deploy-prod.yml" in st.reason
    assert service(found=[{**DEPLOY, "dispatchable": False}])[0].promote_status(settings()).state == "blocked"


def test_a_local_repo_has_nothing_to_deploy_from():
    assert service()[0].promote_status(settings("local")).state == "blocked"


def test_a_deploy_that_is_running_is_not_started_again_and_a_failed_one_can_be_retried():
    svc, observer = service(rows=[prow("A-1")], observer=Observer({"A-1": "started"}))
    assert svc.promote_status(settings()).state == "running"
    with pytest.raises(ReleaseRefused):
        svc.release(settings())
    assert observer.started == []
    assert service(rows=[prow("A-1")], observer=Observer({"A-1": "failed"}))[0].promote_status(settings()).state == "ready"


def test_no_github_main_is_refused():
    svc, observer = service(workspace=Workspace(head=None))
    with pytest.raises(ReleaseRefused):
        svc.release(settings())
    assert observer.started == []


def test_the_sprint_list_shows_how_far_prod_has_got_for_each_sprint():
    sprints = [sprint("3", "closed", (("A-1", "deployed"),)), sprint("2", "closed", (("A-2", "deployed"),)),
               sprint("1", "closed", (("A-3", "deployed"),))]
    svc, _ = service(sprints, observer=Observer({"A-1": "success", "A-2": "started"}))
    assert {s.id: s.state for s in svc.sprints(settings())} == {"3": "released", "2": "running", "1": ""}


def test_the_sprint_list_counts_done_tickets():
    s, = service([sprint("2", tickets=(("A-1", "deployed"), ("A-2", "in_dev")))])[0].sprints(settings())
    assert (s.done, s.total) == (1, 2)


def test_not_done_tickets_of_a_closed_sprint_move_to_the_next_upcoming_sprint():
    sprints = [sprint("4", "future", (), name="Sprint 4"), sprint("5", "future", (), name="Sprint 5"),
               sprint("3", tickets=(("A-1", "deployed"), ("A-2", "in_dev"), ("A-3", "backlog")), name="Sprint 3")]
    sprints[0]["start_date"], sprints[1]["start_date"] = 200, 100
    carry = service(sprints)[0].carry_over()
    assert carry.keys == ["A-2", "A-3"] and carry.from_sprints == ["Sprint 3"]
    assert carry.target == {"id": "5", "name": "Sprint 5"}  # the one that starts first


def test_with_no_upcoming_sprint_there_is_nowhere_to_move_them():
    carry = service([sprint("3", tickets=(("A-2", "in_dev"),))])[0].carry_over()
    assert carry.keys == ["A-2"] and carry.target is None


def test_nothing_carries_over_when_the_closed_sprint_is_all_done_or_the_sprint_is_open():
    assert service([sprint("3"), sprint("4", "future", ())])[0].carry_over() is None
    assert service([sprint("3", "active", (("A-2", "in_dev"),))])[0].carry_over() is None
