"""The release: a closed sprint is deployed through the repo's deploy-prod.yml, for main's latest commit."""
import pytest

from wf.application.harness.release import ReleaseRefused, ReleaseService
from wf.application.settings import RepoSettings, Settings

SHA = "b" * 40
DEPLOY = {"file": "deploy-prod.yml", "name": "Deploy to prod", "dispatchable": True, "takes_commit": True}


class Queries:
    def __init__(self, sprints): self.sprints = sprints
    def sprint_rows(self): return self.sprints


class Observer:
    def __init__(self, states=None): self.states, self.started = states or {}, []
    def prod_state(self, key): return self.states.get(key)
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


def settings(forge="github"):
    return Settings(repos=(RepoSettings("fokist", "/p", "o/r", forge),))


def service(sprints, found=(DEPLOY,), observer=None, workspace=None):
    observer = observer or Observer()
    return ReleaseService(queries=Queries(sprints), workspace=workspace or Workspace(), observer=observer,
                          forge=Forge(list(found))), observer


def states(svc, s=None):
    return {x.id: x.state for x in svc.sprints(s or settings())}


def test_an_open_sprint_cannot_be_deployed_even_when_every_ticket_is_done():
    svc, _ = service([sprint("2", "active"), sprint("1", "future")])
    assert states(svc) == {"2": "open", "1": "open"}
    with pytest.raises(ReleaseRefused):
        svc.release(settings())


def test_only_the_most_recently_closed_sprint_can_be_deployed():
    svc, _ = service([sprint("3", "active"), sprint("2"), sprint("1")])
    assert states(svc) == {"3": "open", "2": "ready", "1": "earlier"}


def test_release_starts_deploy_prod_for_mains_commit_and_notes_the_done_tickets_of_that_sprint():
    svc, observer = service([sprint("2", tickets=(("A-1", "deployed"), ("A-2", "in_dev"), ("A-3", "deployed")))])
    assert svc.release(settings()) == SHA
    assert observer.started == [(["A-1", "A-3"], "o/r", "deploy-prod.yml", "Deploy to prod", SHA)]


def test_the_index_counts_done_tickets():
    s, = service([sprint("2", tickets=(("A-1", "deployed"), ("A-2", "in_dev")))])[0].sprints(settings())
    assert (s.done, s.total) == (1, 2)


def test_a_closed_sprint_with_nothing_done_is_blocked():
    svc, _ = service([sprint("2", tickets=(("A-1", "in_dev"),))])
    assert states(svc) == {"2": "blocked"}


def test_a_repo_without_deploy_prod_yml_is_told_to_add_it():
    other = {"file": "infra-aws.yml", "name": "Infra (AWS)", "dispatchable": True, "takes_commit": False}
    s, = service([sprint("2")], found=[other])[0].sprints(settings())
    assert s.state == "blocked" and "deploy-prod.yml" in s.reason
    s, = service([sprint("2")], found=[{**DEPLOY, "dispatchable": False}])[0].sprints(settings())
    assert s.state == "blocked"


def test_a_local_repo_has_nothing_to_deploy_from():
    assert states(service([sprint("2")])[0], settings("local")) == {"2": "blocked"}


def test_a_started_or_finished_release_is_not_started_again():
    svc, observer = service([sprint("2")], observer=Observer({"A-1": "started"}))
    assert states(svc) == {"2": "running"}
    with pytest.raises(ReleaseRefused):
        svc.release(settings())
    assert observer.started == []
    assert states(service([sprint("2")], observer=Observer({"A-1": "success"}))[0]) == {"2": "released"}


def test_a_failed_release_can_be_started_again():
    assert states(service([sprint("2")], observer=Observer({"A-1": "failed"}))[0]) == {"2": "ready"}


def test_no_github_main_is_refused():
    svc, observer = service([sprint("2")], workspace=Workspace(head=None))
    with pytest.raises(ReleaseRefused):
        svc.release(settings())
    assert observer.started == []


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
