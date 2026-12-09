"""The setup steps: states worked out from the config, one list for the web and the terminal, nothing stored but choices."""
import json

from pokepod.domain.workspace import setup_steps as st
from pokepod.domain.workspace.config import Config


def state(cfg, step, facts=st.Facts()):
    return next(s for s in st.statuses(cfg, facts) if s.step.id == step)


def complete():
    cfg = Config()
    cfg.add_repo("api", "/code/api", "acme/api", forge="github")
    cfg.add_board("jira", "12")
    cfg.set_project_commands(test_cmd="pnpm test", app_cmd="pnpm dev")
    cfg.set_commands("qa", [{"pattern": "pnpm typecheck"}])
    cfg.set_automation("manual")
    cfg.set_telemetry_consent(False, 1)
    cfg.confirm_setup_step("integrations")
    return cfg


def test_the_steps_are_ten_in_a_fixed_order_with_a_summary_last():
    assert st.IDS == ("machine", "jira", "repos", "commands", "apps", "agent_commands", "automation", "integrations",
                      "sharing", "summary")
    assert all(s.why and s.title for s in st.STEPS)


def test_an_empty_config_is_a_new_install_and_has_every_step_not_started():
    cfg = Config()
    assert st.is_new(cfg) and {s.state for s in st.statuses(cfg)} == {st.NOT_STARTED}
    assert st.first_open(st.statuses(cfg)) == "machine"


def test_a_valid_saved_value_is_done_an_unset_one_not_started():
    cfg = Config()
    cfg.add_board("jira", "12")
    assert state(cfg, "jira").state == st.DONE and state(cfg, "repos").state == st.NOT_STARTED
    cfg.set_project_commands(test_cmd="pnpm test")
    assert state(cfg, "commands").state == st.DONE
    assert state(Config(), "commands", st.Facts(test_found=True)).state == st.DONE  # found in the repo


def test_a_saved_but_failing_value_needs_attention_with_the_reason():
    cfg = Config()
    cfg.add_repo("api", "/code/api")  # linked with no source control
    s = state(cfg, "repos")
    assert s.state == st.ATTENTION and "api has no source control" in s.reason
    cfg.set_repo_forge("api", "github")
    assert state(cfg, "repos").state == st.DONE
    assert state(cfg, "repos", st.Facts(missing_paths=("api",))).state == st.ATTENTION
    cfg.set_setup_broken("jira", "the token expired")
    cfg.add_board("jira", "12")
    assert state(cfg, "jira").state == st.ATTENTION and state(cfg, "jira").reason == "the token expired"


def test_skipped_is_remembered_but_a_valid_value_still_counts_as_done():
    cfg = Config()
    cfg.skip_setup_step("sharing")
    assert state(cfg, "sharing").state == st.SKIPPED
    cfg.set_telemetry_consent(True, 5)
    assert state(cfg, "sharing").state == st.DONE


def test_agent_commands_and_sharing_are_never_done_by_default():
    cfg = Config()
    assert state(cfg, "agent_commands").state == st.NOT_STARTED and state(cfg, "sharing").state == st.NOT_STARTED
    assert cfg.telemetry.consent == "" and cfg.agents.commands == {}


def test_apps_wait_for_the_person_when_a_repo_has_several():
    cfg = Config()
    assert state(cfg, "apps", st.Facts(apps_to_set_up=True, app_candidates=True)).state == st.NOT_STARTED
    cfg.set_project_commands(app_cmd="none")
    assert state(cfg, "apps").state == st.DONE


def test_resume_goes_to_the_first_open_step_and_the_summary_is_done_with_the_rest():
    cfg = Config()
    cfg.add_board("jira", "12")
    sts = st.statuses(cfg)
    assert st.first_open(sts) == "machine" or st.first_open(sts) == "repos"
    cfg.confirm_setup_step("machine")
    assert st.first_open(st.statuses(cfg)) == "repos"
    full = st.statuses(complete(), st.Facts(app_candidates=True))
    assert [s.state for s in full] == [st.DONE] * 10 and st.first_open(full) == "summary"


def test_a_notice_only_for_an_install_in_use_with_something_open_and_not_dismissed():
    assert not st.needs_notice(Config(), st.statuses(Config()))  # new: the stepper stands in
    cfg = Config()
    cfg.add_board("jira", "12")
    sts = st.statuses(cfg)
    assert st.needs_notice(cfg, sts) and st.notice_text(sts).startswith("Finish setting up Pokepod (")
    cfg.setup.dismissed = True
    assert not st.needs_notice(cfg, st.statuses(cfg))
    done = complete()
    assert not st.needs_notice(done, st.statuses(done, st.Facts(app_candidates=True)))


def test_a_save_shows_old_and_new_only_where_it_overwrites_something():
    assert st.changes({"test_cmd": "make test", "install": ""}, {"test_cmd": "pnpm test", "install": "pnpm i"}) == \
        [("test_cmd", "make test", "pnpm test")]
    assert st.changes({"a": "x"}, {"a": "x"}) == []


def test_an_untouched_config_saves_exactly_as_before_and_choices_round_trip():
    assert "setup" not in Config().to_dict()
    cfg = Config()
    cfg.skip_setup_step("sharing")
    cfg.confirm_setup_step("machine")
    cfg.set_setup_broken("jira", "down")
    again = Config.from_dict(json.loads(json.dumps(cfg.to_dict())))
    assert again.setup.skipped == ["sharing"] and again.setup.confirmed == ["machine"] and again.setup.broken == {"jira": "down"}


def test_a_repo_cannot_be_given_no_source_control():
    import pytest
    from pokepod.domain.workspace.config import ConfigError
    cfg = Config()
    cfg.add_repo("api", "/code/api")
    with pytest.raises(ConfigError):
        cfg.set_repo_forge("api", "")


def test_a_new_installs_defaults_must_be_confirmed_but_an_install_in_use_keeps_its_own():
    fresh = Config()
    fresh.set_automation("autopilot")  # what a new install starts with
    fresh.plugins["x"] = __import__("pokepod.domain.workspace.config", fromlist=["PluginConfig"]).PluginConfig(enabled=True)
    assert state(fresh, "automation").state == st.NOT_STARTED and state(fresh, "integrations").state == st.NOT_STARTED
    fresh.add_board("jira", "12")  # in use now, but setup began in the stepper: still not chosen
    fresh.setup.started = True
    assert state(fresh, "automation").state == st.NOT_STARTED
    fresh.confirm_setup_step("automation")
    assert state(fresh, "automation").state == st.DONE
    old = Config()  # an install that predates setup, in use, with its own values
    old.add_board("jira", "12")
    old.set_automation("manual")
    old.plugins["x"] = fresh.plugins["x"]
    assert state(old, "automation").state == st.DONE and state(old, "integrations").state == st.DONE


def test_not_now_on_several_apps_is_skipped_and_never_done():
    cfg = Config()
    cfg.agents.apps_skipped = True
    assert state(cfg, "apps", st.Facts(apps_to_set_up=True, app_candidates=True)).state == st.SKIPPED
    cfg.set_project_commands(app_cmd="pnpm dev")
    assert state(cfg, "apps").state == st.DONE
