"""Every setup step answers a press with what was found, what changed and what is next (#155), never a bare "It works."."""
import re

import pytest

from pokepod.bootstrap import Container
from pokepod.domain.workspace import setup_steps as steps
from pokepod.application.workspace.setup import CheckResult
from tests.entrypoints.test_setup_stepper import full_config, world  # noqa: F401  (the fixture)

READ = {"name": "Acme Pod", "site": "acme.atlassian.net", "sprint": "Sprint 4", "active": 6, "backlog": 21, "seconds": 24}


@pytest.fixture
def linked(world, monkeypatch):  # noqa: F811
    world.write(full_config(world.tmp))
    world.read = dict(READ)
    monkeypatch.setattr(Container, "read_jira_now", lambda self: world.read)
    return world


def part(body: str, name: str) -> list[str]:
    return [re.sub(r"<[^>]+>", " ", m).strip() for m in re.findall(rf'data-part="{name}"[^>]*>(.*?)</(?:p|ul|a|button)>', body, re.S)]


PRESS = {"machine": ("/setup/machine/test", {}), "jira": ("/setup/jira/save", {"ref": "12"}),
         "repos": ("/setup/repos/save", {"forge_api": "github", "remote_api": "acme/api"}),
         "commands": ("/setup/commands/save", {"test_cmd": "npm test", "confirm": "yes"}),
         "apps": ("/setup/apps/test", {}), "agent_commands": ("/setup/agent_commands/confirm", {}),
         "automation": ("/setup/automation/save", {"preset": "manual", "total": "1"}),
         "integrations": ("/setup/integrations/confirm", {}), "sharing": ("/setup/sharing/save", {"answer": "no"}),
         "summary": ("", {})}


@pytest.mark.parametrize("step", steps.IDS)
def test_every_step_says_what_was_found_what_changed_and_what_is_next(linked, step):
    url, data = PRESS[step]
    if url:
        r = linked.post(url, data=data)
        body = linked.get(r.headers["location"]).text if r.status_code == 303 else r.text
    else:
        body = linked.get(f"/setup/{step}").text
    assert body.count('id="step-result"') == 1 and 'aria-live="polite"' in body and "It works." not in body
    assert part(body, "found") and part(body, "changed"), body[body.index('id="step-result"'):][:800]
    assert part(body, "next"), "the card names the next step"
    assert '<p class="ok"' not in body, "one message, not two"


def test_a_linked_board_is_named_with_its_sprint_counts_and_time_and_the_form_keeps_it(linked):
    body = linked.post("/setup/jira/save", data={"ref": "34", "label": "Acme", "confirm": "yes"}).text
    for fact in ("Acme Pod", "acme.atlassian.net", "Sprint 4", "6 tickets", "21 tickets", "24s", "workflow.json",
                 "Next: Repos and source control"):
        assert fact in body, fact
    assert 'value="34"' in body and 'value="Acme"' in body
    assert '<details id="change-board">' in body and body.index('id="change-board"') < body.index("connect the Atlassian")


def test_a_board_with_nothing_in_the_sprint_is_a_warning_that_asks(linked):
    linked.read.update(active=0)
    body = linked.post("/setup/jira/save", data={"ref": "12"}).text
    assert 'data-tone="warn"' in body and "nothing to work on" in body and "/setup/jira/confirm?then=next" in body
    assert linked.post("/setup/jira/confirm?then=next").headers["location"].startswith("/setup/repos")


def test_tickets_that_cannot_be_read_say_why(linked):
    linked.read.clear()
    linked.read.update(error="Atlassian needs you to sign in again")
    body = linked.post("/setup/jira/test").text
    assert 'data-tone="warn"' in body and "could not be read: Atlassian needs you to sign in again" in body


def test_a_failed_check_shows_one_failure_not_two(linked):
    linked.results["repos"] = CheckResult(False, "api: not a git repository: /gone", (("fail", "api", "not a git repository"),))
    body = linked.post("/setup/repos/test").text
    assert 'data-tone="bad"' in body and "This did not work." in body and "Needs attention:" not in body
