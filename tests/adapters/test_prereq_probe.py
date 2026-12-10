"""Issue 105: the checks on this machine read no credential and print none. Fake runner: no AWS, no Docker."""
import subprocess

from pokepod.adapters.env.prereqs import Probe


def runner(code=0, out="", err="", missing=False, seen=None):
    def run(args, **kw):
        if seen is not None:
            seen.append(args)
        if missing:
            raise FileNotFoundError(args[0])
        return subprocess.CompletedProcess(args, code, out, err)
    return run


def test_a_live_login_is_only_an_exit_code_and_the_account_it_printed_is_dropped():
    seen = []
    probe = Probe(run=runner(0, "123456789012\n", seen=seen), environ={})
    assert probe.aws_session("rcc-dev") == "live"
    assert seen[0][:3] == ["aws", "sts", "get-caller-identity"] and "--profile" in seen[0]


def test_an_expired_session_a_signed_out_profile_and_a_missing_cli_are_told_apart():
    assert Probe(run=runner(255, err="Token is expired. To refresh this SSO session run 'aws sso login'"), environ={}).aws_session("p") == "expired"
    assert Probe(run=runner(255, err="Unable to locate credentials"), environ={}).aws_session("p") == "not-signed-in"
    assert Probe(run=runner(missing=True), environ={}).aws_session("p") == "none"


def test_a_profile_name_that_is_not_a_plain_name_is_never_passed_to_a_command():
    seen = []
    assert Probe(run=runner(0, seen=seen), environ={}).aws_session("x; rm -rf /") == "not-signed-in" and seen == []


def test_docker_and_containers():
    assert Probe(run=runner(0, "24.0"), environ={}).docker_running()
    assert not Probe(run=runner(1), environ={}).docker_running()
    assert not Probe(run=runner(missing=True), environ={}).docker_running()
    assert "postgres" in "".join(Probe(run=runner(0, "db postgres:16\n"), environ={}).containers_up())


def test_variables_are_found_by_name_in_the_environment_and_env_files_and_values_are_never_kept(tmp_path):
    (tmp_path / "apps" / "link").mkdir(parents=True)
    (tmp_path / "apps" / "link" / ".env.local").write_text("LINK_DB_URL=postgres://user:hunter2@host/db\n# note\nexport LINK_KEY=abc\n")
    probe = Probe(str(tmp_path), "apps/link", environ={"HOME": "/h"})
    names = probe.env_names()
    assert {"LINK_DB_URL", "LINK_KEY", "HOME"} <= names
    assert "hunter2" not in repr(names) and "abc" not in names
