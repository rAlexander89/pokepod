"""Pokepod, not the agent, decides who can fix a flag and what the person can press."""
from pokepod.domain.board import flag_cause as fc

RCC = [{"name": "refi-idp-web", "root": "idp/web", "command": "x"}, {"name": "link", "root": "apps/link", "command": "y"}]
EITQ = {"kind": "stuck", "who_fixes": "pokepod", "summary": "QA can't open apps/link in a browser.",
        "ask": "Point QA at apps/link with a bot account, or allow `pnpm --filter link exec tsc --noEmit` for run_command.",
        "detail": "run_command is off for the qa role: no command is allowed yet. This run has no bot account.",
        "options": ["Point QA app command at apps/link with a bot account", "Allow qa run_command patterns for typecheck",
                    "Verify the layout by hand and approve"]}


def test_the_causes_come_from_what_the_flag_says_and_whether_apps_are_set_up():
    assert fc.causes(EITQ, apps_unset=True) == [fc.APPS, fc.LOGIN, fc.COMMANDS]
    assert fc.causes(EITQ, apps_unset=False) == [fc.LOGIN, fc.COMMANDS]
    plain = {"kind": "stuck", "who_fixes": "pokepod", "summary": "The approval could not be recorded.", "ask": "", "detail": ""}
    assert fc.causes(plain, apps_unset=True) == []


def test_the_fixer_is_the_person_for_their_causes_whatever_the_agent_said():
    found = fc.causes(EITQ, apps_unset=True)
    assert fc.fixer(found, "pokepod") == "person" and not fc.reportable(found, EITQ)


def test_a_real_pokepod_fault_is_still_reportable():
    plain = {"kind": "stuck", "who_fixes": "pokepod", "summary": "The approval could not be recorded.", "ask": "", "detail": ""}
    found = fc.causes(plain, apps_unset=True)
    assert fc.fixer(found, "pokepod") == "pokepod" and fc.reportable(found, plain)


def test_the_actions_open_the_setting_with_what_was_asked_for_filled_in():
    found = fc.causes(EITQ, apps_unset=True)
    labels = {a["cause"]: a for a in fc.actions(found, EITQ, RCC)}
    assert labels[fc.APPS]["label"] == "Open Settings > Apps" and "candidate=link" in labels[fc.APPS]["href"]
    assert labels[fc.LOGIN]["label"] == "Add a bot account" and labels[fc.LOGIN]["href"].endswith("#sign-in")
    assert labels[fc.COMMANDS]["label"] == "Allow commands for qa"
    assert "commands_role=qa" in labels[fc.COMMANDS]["href"] and "commands_add=pnpm%20--filter%20link%20exec%20tsc%20--noEmit" in labels[fc.COMMANDS]["href"]


def test_suggested_answers_that_are_settings_become_actions_and_the_rest_stay():
    found = fc.causes(EITQ, apps_unset=True)
    assert fc.options_left(found, EITQ["options"]) == ["Verify the layout by hand and approve"]
    assert fc.options_left([], EITQ["options"]) == EITQ["options"]


def test_the_candidate_is_found_by_folder_or_name_or_taken_from_pokepods_own_flag():
    assert fc.pointed(EITQ, RCC) == "link"
    assert fc.pointed({"summary": "nothing here", "app": "refi-idp-web"}, RCC) == "refi-idp-web"
    assert fc.pointed({"summary": "nothing here"}, RCC) == ""
