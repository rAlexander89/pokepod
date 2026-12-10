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


def test_a_registry_401_with_an_untracked_npmrc_asks_to_carry_it_and_records_no_value(tmp_path):
    from pokepod.adapters.env import env_files
    token = "npm_S3NTINEL_token_9f8e7d"

    class WithRegistry(Env):
        def untracked(self):
            return sorted(str(p.relative_to(self.repo)) for p in self.repo.rglob(".npmrc"))

    env = WithRegistry(tmp_path, [cand()], {".npmrc": f"//npm.acme.test/:_authToken={token}\n"},
                       start=lambda c, t: "sh: astro: command not found\n")
    env.install_failure = {"kind": "registry_auth", "line": "ERR_PNPM_FETCH_401 Unauthorized", "fix": "The package registry wants a login."}
    plain_start = env.start
    env.start = lambda command, tree: {**plain_start(command, tree), "install": env.install_failure}
    s, notes = scout(tmp_path, env)
    s.run(APP)
    note = notes.get("/r", "link")
    assert note["carry_files"] == [{"path": ".npmrc", "holds": ["//npm.acme.test/:_authToken"], "decision": "ask"}]
    assert note["asks"][0].startswith("Registry login needed. `.npmrc` is not tracked by git")
    assert token not in json.dumps(note)
    # once the person says yes it is in the checkout the next run installs in, and no longer asked
    s2, notes2 = scout(tmp_path, env, carried={".npmrc": "link"})
    s2.run(APP)
    assert env_files.kind(".npmrc") == "registry" and not any(a.startswith("Registry login needed") for a in notes2.get("/r", "link")["asks"])


def test_a_denied_registry_file_is_not_asked_about_again(tmp_path):
    class WithRegistry(Env):
        def untracked(self):
            return sorted(str(p.relative_to(self.repo)) for p in self.repo.rglob(".npmrc"))

    env = WithRegistry(tmp_path, [cand()], {".npmrc": "//npm.acme.test/:_authToken=abc12345\n"})
    env.install_failure = {"kind": "registry_auth", "line": "ERR_PNPM_FETCH_401", "fix": "The package registry wants a login."}
    env.start = lambda command, tree: {"ok": False, "message": "x", "tail": "", "install": env.install_failure}
    s, notes = scout(tmp_path, env, carried={".npmrc": "no"})
    s.run(APP)
    note = notes.get("/r", "link")
    assert note["carry_files"] == [] and not any(a.startswith("Registry login needed") for a in note["asks"])
    assert note["asks"] == ["The package registry wants a login."]
