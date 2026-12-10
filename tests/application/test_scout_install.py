"""An install that failed is what the scout reports, not "wrong script", and a note that blamed the script wrongly is read again."""
import json

from pokepod.domain.workspace import scout as rules
from tests.application.test_scout import APP, Env, cand, scout


def test_a_failed_install_is_recorded_as_such_with_its_fix_and_the_command_is_not_blamed(tmp_path):
    env = Env(tmp_path, [cand()], start=lambda c, t: "sh: astro: command not found\n")
    env.install_failure = {"kind": "node_engine", "line": "ERR_PNPM_UNSUPPORTED_ENGINE  Unsupported environment",
                           "fix": "Switch to the Node version in .nvmrc, then try again."}
    plain_start = env.start

    def start(command, tree):  # what MachineEnvironment.start does: tell the scout the install failed first
        return {**plain_start(command, tree), "install": env.install_failure}

    env.start = start
    s, notes = scout(tmp_path, env)
    out = s.run(APP)
    note = notes.get("/r", "link")
    assert out["outcome"] == "needs_person"
    assert note["tried"][0]["outcome"] == "install_failed" and "UNSUPPORTED_ENGINE" in note["tried"][0]["line"]
    assert note["known_errors"][0]["kind"] == "install_failed" and note["known_errors"][0]["name"] == "node_engine"
    assert any("Node version" in a for a in note["asks"])
    assert not rules.failed_before(note, cand()["command"])


def test_a_missing_tool_without_an_install_failure_asks_the_person_and_is_not_a_wrong_script(tmp_path):
    env = Env(tmp_path, [cand()], start=lambda c, t: "sh: sst: command not found\n")
    s, notes = scout(tmp_path, env)
    s.run(APP)
    note = notes.get("/r", "link")
    assert note["known_errors"][0]["kind"] == "missing_tool" and "`sst`" in note["known_errors"][0]["fix"]
    assert any("install" in a for a in note["asks"])
    assert not rules.failed_before(note, cand()["command"])


def test_a_script_that_really_does_not_exist_still_goes_last(tmp_path):
    env = Env(tmp_path, [cand()], start=lambda c, t: "ERR_PNPM_NO_SCRIPT  Missing script: dev\n")
    s, notes = scout(tmp_path, env)
    s.run(APP)
    assert rules.failed_before(notes.get("/r", "link"), cand()["command"])


def test_an_old_note_that_called_a_missing_tool_a_wrong_script_does_not_keep_the_command_last():
    command = "pnpm --filter link run dev --port {port}"
    old = {"tried": [{"command": command, "outcome": "wrong_script", "line": "sh: astro: command not found"}]}
    assert rules.failed_before(old, command) is False
    kept = {"tried": [{"command": command, "outcome": "wrong_script", "line": "ERR_PNPM_NO_SCRIPT Missing script: dev"}]}
    assert rules.failed_before(kept, command) is True
