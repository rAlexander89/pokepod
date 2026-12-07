"""The per-role run_command allowlist: edited on the Settings page, shown on the Agents page, never open to a role that may not have it."""
import json

import pytest
from fastapi.testclient import TestClient

from pokepod.adapters.config import workspace as cfgmod
from pokepod.application.settings import Settings
from pokepod.domain.workspace.config import Config, ConfigError
from pokepod.entrypoints.web.app import create_app
from tests.builders import make_repo, migrated


@pytest.fixture
def parts(tmp_path):
    repo = make_repo(tmp_path / "app")
    (repo / "package.json").write_text("{}")
    (repo / "pnpm-lock.yaml").write_text("")
    (repo / "Makefile").write_text("build:\n")
    db = migrated(tmp_path)
    cfg = tmp_path / "workflow.json"
    c = Config()
    c.add_repo("app", str(repo))
    cfgmod.save(c, cfg)
    return TestClient(create_app(config_path=cfg, db_path=db, webhook_token="t")), cfg


def saved(cfg):
    return cfgmod.load(cfg).agents.commands


def test_it_is_off_for_every_role_by_default_and_the_pages_say_so(parts):
    client, cfg = parts
    assert saved(cfg) == {}
    settings = client.get("/settings").text
    assert "Agent commands (run_command)" in settings and settings.count("off</span>") >= 3
    agents = client.get("/agents-admin").text
    assert "Shell access (run_command)" in agents and "none: every command is refused" in agents
    assert "Settings" in agents


def test_a_person_allows_commands_for_a_role_and_both_pages_show_them(parts):
    client, cfg = parts
    r = client.post("/settings/commands", data={"role": "dev", "patterns": "pnpm lint\n[network] pnpm install --frozen-lockfile\n\n"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert saved(cfg) == {"dev": [{"pattern": "pnpm lint", "network": False},
                                  {"pattern": "pnpm install --frozen-lockfile", "network": True}]}
    assert "[network] pnpm install --frozen-lockfile" in client.get("/settings").text
    agents = client.get("/agents-admin").text
    assert "<code>pnpm lint</code>" in agents and "(network)" in agents
    assert "<td>dev</td><td>on</td>" in agents and "<td>qa</td><td>off</td>" in agents
    assert "<code>pnpm lint</code>" in client.get("/agents-admin/dev").text


def test_editing_to_empty_turns_it_off_again(parts):
    client, cfg = parts
    client.post("/settings/commands", data={"role": "qa", "patterns": "make lint"})
    client.post("/settings/commands", data={"role": "qa", "patterns": "  \n"})
    assert saved(cfg) == {}


@pytest.mark.parametrize("role", ["pr_review", "perf_review", "product", "staff", "triage", "pr_agent", "oncall", "nobody", ""])
def test_a_role_that_may_not_have_a_shell_cannot_be_given_one_from_the_page(parts, role):
    client, cfg = parts
    r = client.post("/settings/commands", data={"role": role, "patterns": "make lint"}, follow_redirects=False)
    assert "failed=1" in r.headers["location"] and saved(cfg) == {}
    assert "agent-commands" in r.headers["location"]


@pytest.mark.parametrize("line", ["git push", "git remote add x y", "curl http://x", "ssh host", "sudo make", "env", "bash -c x", "make a; make b",
                                  "make $(id)", "*", "git config *", "chmod -R 777 ."])
def test_a_pattern_that_could_never_run_is_turned_away_and_nothing_is_saved(parts, line):
    client, cfg = parts
    client.post("/settings/commands", data={"role": "dev", "patterns": "make lint"})
    r = client.post("/settings/commands", data={"role": "dev", "patterns": f"make build\n{line}"}, follow_redirects=False)
    assert "failed=1" in r.headers["location"] and "was+not+added" in r.headers["location"].replace("%20", "+")
    assert saved(cfg) == {"dev": [{"pattern": "make lint", "network": False}]}


def test_presets_come_from_the_repos_files_and_add_to_what_a_role_has(parts):
    client, cfg = parts
    page = client.get("/settings").text
    assert "Node (pnpm)" in page and "make: build, lint, check" in page and "dotnet" not in page.split("Add for")[1].split("</div>")[0]
    client.post("/settings/commands", data={"role": "dev", "patterns": "make build"})
    r = client.post("/settings/commands/preset", data={"role": "dev", "preset": "make"}, follow_redirects=False)
    assert "Added+2" in r.headers["location"].replace("%20", "+")
    patterns = [e["pattern"] for e in saved(cfg)["dev"]]
    assert patterns == ["make build", "make lint", "make check"]
    client.post("/settings/commands/preset", data={"role": "qa", "preset": "node"})
    assert {"pattern": "pnpm install --frozen-lockfile", "network": True} in saved(cfg)["qa"]


def test_a_preset_the_repo_does_not_suggest_or_for_a_forbidden_role_is_refused(parts):
    client, cfg = parts
    for data in ({"role": "dev", "preset": "dotnet"}, {"role": "pr_review", "preset": "make"}, {"role": "dev", "preset": "nope"}):
        r = client.post("/settings/commands/preset", data=data, follow_redirects=False)
        assert "failed=1" in r.headers["location"]
    assert saved(cfg) == {}


# --- the config and Settings ----------------------------------------------------------------------------------------

def test_the_config_round_trips_and_a_forbidden_role_in_a_hand_edited_file_still_gets_nothing(tmp_path):
    c = Config()
    c.set_commands("performance", [{"pattern": "make lint", "network": True}])
    cfg = tmp_path / "w.json"
    cfgmod.save(c, cfg)
    assert json.loads(cfg.read_text())["agents"]["commands"] == {"performance": [{"pattern": "make lint", "network": True}]}
    s = Settings(commands={"performance": [{"pattern": "make lint"}], "pr_review": [{"pattern": "make lint"}], "triage": [{"pattern": "x"}]})
    assert [r.pattern for r in s.commands_for("performance")] == ["make lint"]
    assert s.commands_for("pr_review") == () and s.commands_for("triage") == () and s.commands_for("dev") == ()


def test_set_commands_refuses_a_role_with_no_shell_and_keeps_the_old_list():
    c = Config()
    c.set_commands("dev", [{"pattern": "make lint"}])
    with pytest.raises(ConfigError):
        c.set_commands("pr_review", [{"pattern": "make build"}])
    assert c.agents.commands == {"dev": [{"pattern": "make lint", "network": False}]}


def test_the_network_flag_must_be_true_to_count():
    c = Config()
    c.set_commands("dev", [{"pattern": "make a", "network": "yes"}, {"pattern": "make b", "network": True}])
    assert [e["network"] for e in c.agents.commands["dev"]] == [False, True]
