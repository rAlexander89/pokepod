import pytest
from pokepod.adapters.config import workspace as c


def test_add_repo_dedupes_and_validates():
    cfg = c.Config()
    assert cfg.add_repo("api", "/srv/pokepod/api.git") is True
    assert cfg.add_repo("api", "/elsewhere") is False
    with pytest.raises(c.ConfigError):
        cfg.add_repo("Not A Name", "/srv/x")
    with pytest.raises(c.ConfigError):
        cfg.add_repo("web", "  ")


def test_board_refs_must_be_numeric_jira_ids():
    cfg = c.Config()
    assert cfg.add_board("jira", "12") is True
    with pytest.raises(c.ConfigError):
        cfg.add_board("jira", "ABC-board")
    with pytest.raises(c.ConfigError):
        cfg.add_board("github", "acme/3")


def test_remove(tmp_path):
    cfg = c.Config()
    cfg.add_repo("api", "/srv/pokepod/api.git")
    cfg.add_board("jira", "12")
    assert cfg.remove_repo("api") is True
    assert cfg.remove_repo("api") is False
    assert cfg.remove_board("jira", "12") is True


def test_save_and_load_roundtrip(tmp_path):
    path = tmp_path / "workflow.json"
    cfg = c.Config()
    cfg.add_repo("api", "/srv/pokepod/api.git")
    cfg.add_board("jira", "12", label="Platform")
    c.save(cfg, path)
    loaded = c.load(path)
    assert {**loaded.to_dict(), "plugins": {}} == cfg.to_dict()  # the bundled plugins are added on load
    assert all(p.enabled for p in loaded.plugins.values()) and len(loaded.plugins) == 5


# every step a person may switch: on, except research (theirs to start) and triage
AUTOPILOT = {"research": "manual", "dev": "auto", "pr_review": "auto", "perf_review": "auto", "qa": "auto", "pp_dev": "auto",
             "pr_agent": "auto", "replanning": "auto", "triage": "manual"}


def test_load_missing_file_is_empty_and_manual(tmp_path):
    assert c.load(tmp_path / "nope.json").to_dict() == {
        "schema_version": 2,
        "plugins": {name: {"enabled": True, "settings": {}} for name in c.bundled_plugins()},
        "providers": {},
        "repos": [],
        "boards": [],
        "model": {
            "provider": "ollama",
            "model": "qwen3.5:9b",
            "base_url": "http://127.0.0.1:11434",
            "api_key_env": "ANTHROPIC_API_KEY",
            "claude_code_access": False,
            "claude_code_chosen": False,
            "claude_code_auto": False,
            "claude_code_disallowed": False,
        },
        "agents": {"runs_dir": "~/pokepod-runs", "test_cmd": "make test", "intake": True, "qa_planner": True, "work_review": True, "build_cmd": [], "github_check_minutes": 2, "polling": {}, "stale_after_hours": 4, "install_cmd": "", "model": "claude-sonnet-5-5", "app_cmd": "", "app_url": "", "regression_url": "", "auto_run": False, "automation": {}, "plan_approval": True, "plan_for_ready_tickets": True, "pokerun_approval": False, "pr_replies": "ask", "max_concurrent_runs": 1, "max_concurrent": {}, "parallel_safe_repos": [], "app_base_port": 0, "commands": {}, "command_timeout": 600, "frontend_globs": [], "browser_threshold": 0.01, "browser_large_change": 10.0, "usage_prediction": True, "plan_model_rotation": True, "scout_attempts": 6, "scout_model": "claude-haiku-5-5", "scout_agent": True, "scout_on_attach": True, "scout_max_usd": 0.25, "worktree_files": {}, "apps_skipped": False, "app_answers": {}, "app_notes": {}, "apps": [], "resolver_agent": True, "paired_runs": False, "paired_per_week": 3},
        "telemetry": {"consent": "", "consented_at": 0, "share": "", "shared_at": 0, "endpoint": "https://pokepod.ai/v1/telemetry"},
        "memory": {"enabled": True, "embedder": "builtin", "remote_endpoint": "", "rescore_runs": 2, "stale_days": 90,
                   "max_records": 5000, "redact": []},
        "bots": {"enabled": False, "domain": "", "roles": [], "credentials_file": ""},
    }


def test_load_rejects_bad_file(tmp_path):
    path = tmp_path / "workflow.json"
    path.write_text("{not json")
    with pytest.raises(c.ConfigError):
        c.load(path)


def test_file_holds_no_credentials(tmp_path):
    path = tmp_path / "workflow.json"
    cfg = c.Config()
    cfg.add_board("jira", "12")
    c.save(cfg, path)
    assert "TOKEN" not in path.read_text().upper()


def test_the_bundled_plugins_are_on_unless_the_file_turns_one_off(tmp_path):
    path = tmp_path / "workflow.json"
    path.write_text('{"schema_version": 2, "plugins": {"rAlexander89/jira": {"enabled": false}}}')
    cfg = c.load(path)
    assert "rAlexander89/jira" not in cfg.enabled_plugins()
    assert set(cfg.enabled_plugins()) == set(c.bundled_plugins()) - {"rAlexander89/jira"}
