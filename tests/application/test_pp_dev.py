"""The PokeRun against real git: tickets that apply together pass, and a collision names both tickets."""

import subprocess

import pytest

from pokepod.adapters.workspace.git import GitWorkspace, ShellTestRunner
from pokepod.application.board.tickets import TicketCommands
from pokepod.application.delivery.integration import IntegrationService
from pokepod.bootstrap import build_event_bus
from tests.fakes import MemoryBoardState, MemoryBoardUnitOfWork


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Queries:
    def __init__(self, state): self.state = state

    def keys_in_stages(self, stages):
        return [{"key": k, "stage": t.stage} for k, t in sorted(self.state.tickets.items()) if t.stage in stages]


class Notices:
    def __init__(self): self.raised = []

    def raise_notice(self, kind, source, message, action="", ticket="", stage=""):
        self.raised.append((ticket, message))


@pytest.fixture
def pod(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.test")
    git(repo, "config", "user.name", "t")
    (repo / "shared.txt").write_text("base\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    workspace = GitWorkspace(repo, runs_dir=tmp_path / "runs")
    state = MemoryBoardState()
    commands = TicketCommands(lambda: MemoryBoardUnitOfWork(state), lambda: 9.0, build_event_bus())
    notices = Notices()
    service = IntegrationService(commands=commands, queries=Queries(state), workspace=workspace,
                                 tests=ShellTestRunner(tmp_path / "runs"), notices=notices)

    def approve(key):
        for role in ("pr_review", "perf_review", "qa"):
            commands.record_approval(key, role, git(repo, "rev-parse", f"pp-{key}"))

    def ticket(key, name, text, approved=True):
        state.add_ticket(key, "qa_approved", summary=key)
        wt = workspace.ensure_worktree(key)
        (wt / name).write_text(text)
        git(wt, "add", "-A")
        git(wt, "commit", "-qm", f"{key}: change {name}")
        if approved:
            approve(key)

    return repo, tmp_path, state, service, notices, ticket


def test_tickets_that_apply_together_pass_one_after_the_other(pod):
    repo, tmp_path, state, service, notices, ticket = pod
    ticket("K-1", "one.txt", "1\n")
    ticket("K-2", "two.txt", "2\n")
    assert service.pending() == ["K-1", "K-2"]
    assert service.try_ticket("K-1", "test -f one.txt")
    assert service.try_ticket("K-2", "test -f one.txt && test -f two.txt")
    assert service.pending() == [] and notices.raised == []
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main" and not (repo / "one.txt").exists()


def test_a_collision_flags_the_later_ticket_and_names_both(pod):
    _, _, state, service, notices, ticket = pod
    ticket("K-1", "shared.txt", "mine\n")
    ticket("K-2", "shared.txt", "theirs\n")
    assert service.try_ticket("K-1", "true")
    assert not service.try_ticket("K-2", "true")
    assert notices.raised == [("K-2", "Stuck: PokeRun failed: K-2 collides with K-1 in shared.txt.")]
    assert state.tickets["K-2"].flags == ["needs-human"] and service.pending() == []


def test_failing_tests_on_the_combination_tell_the_person(pod):
    _, _, state, service, notices, ticket = pod
    ticket("K-1", "one.txt", "1\n")
    ticket("K-2", "two.txt", "2\n")
    assert service.try_ticket("K-1", "true")
    assert not service.try_ticket("K-2", "test ! -f one.txt")
    assert "on top of K-1" in notices.raised[0][1] and state.tickets["K-2"].flags == ["needs-human"]


def test_a_ticket_without_all_three_approvals_at_its_commit_is_not_tried(pod):
    _, _, state, service, notices, ticket = pod
    ticket("K-1", "one.txt", "1\n", approved=False)
    assert not service.try_ticket("K-1", "true")
    assert "missing approval from perf_review, pr_review, qa" in notices.raised[0][1]


def test_a_ticket_that_passes_is_ready_to_dispatch(pod):
    _, _, state, service, notices, ticket = pod
    ticket("K-1", "one.txt", "1\n")
    assert service.try_ticket("K-1", "true") and state.tickets["K-1"].stage == "ready_to_dispatch"


def test_a_dependent_ticket_branches_from_its_parents_branch(pod):
    repo, _, state, service, notices, ticket = pod
    ticket("K-1", "one.txt", "1\n")
    state.add_ticket("K-2", "in_dev", summary="two")
    from pokepod.adapters.workspace.git import GitWorkspace
    ws = GitWorkspace(repo, runs_dir=repo.parent / "runs")
    wt = ws.ensure_worktree("K-2", "K-1")
    assert (wt / "one.txt").read_text() == "1\n"
    assert git(wt, "rev-parse", "HEAD") == git(repo, "rev-parse", "pp-K-1")


def test_the_stack_parent_is_the_one_unfinished_prerequisite_that_passed_the_pipeline():
    from pokepod.domain.delivery.roles import stack_parent
    assert stack_parent(["A"], {"A": "ready_to_dispatch"}) == "A"
    assert stack_parent(["A"], {"A": "dispatched"}) == "A"
    assert stack_parent(["A"], {"A": "done"}) is None
    assert stack_parent(["A"], {"A": "in_dev"}) is None
    assert stack_parent(["A", "B"], {"A": "dispatched", "B": "ready_to_dispatch"}) is None
    assert stack_parent(["A", "B"], {"A": "done", "B": "dispatched"}) == "B"
    assert stack_parent([], {}) is None
