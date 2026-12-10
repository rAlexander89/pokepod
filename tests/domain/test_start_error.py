"""Issue 107: the line of a start log that says what is wrong, among noise, with names and never values."""
from pokepod.domain.shared import start_error as se

NOISE = "\n".join(f"warn: Unsupported file type: assets/img{i}.heic" for i in range(50))


def test_a_missing_variable_is_found_under_fifty_warnings():
    log = NOISE + "\nError: Missing environment variable: ENCOMPASS_INSTANCE\n    at boot (src/env.ts:12)\n" + NOISE
    found = se.find(log)
    assert found.kind == se.MISSING_VAR and found.name == "ENCOMPASS_INSTANCE"
    assert "Unsupported file type" not in found.line


def test_each_kind_of_problem_is_told_apart():
    cases = {
        "Token is expired. To refresh this SSO session run 'aws sso login'": se.EXPIRED_LOGIN,
        "Error: listen EADDRINUSE: address already in use :::4321": se.PORT_IN_USE,
        "connect ECONNREFUSED 127.0.0.1:5432": se.SERVICE_DOWN,
        "ENOENT: no such file or directory, open '/repo/apps/link/.env.dev'": se.MISSING_FILE,
        "ERR_PNPM_NO_SCRIPT Missing script: dev": se.WRONG_SCRIPT,
        "DATABASE_URL is not set": se.MISSING_VAR,
    }
    for line, kind in cases.items():
        assert se.find(NOISE + "\n" + line).kind == kind, line


def test_the_missing_file_names_its_path_and_the_variable_names_only_its_name():
    assert se.find("ENOENT: no such file or directory, open '.env.dev'").name == ".env.dev"
    assert se.find("Missing environment variable: API_KEY").name == "API_KEY"


def test_a_log_with_only_warnings_has_no_finding_and_is_not_fatal():
    assert se.find(NOISE) is None and se.fatal(NOISE) is None


def test_only_the_specific_kinds_cut_a_start_short():
    assert se.fatal("Missing environment variable: X") is not None
    assert se.fatal("something failed to compile") is None  # the generic fallback may still clear up


def test_a_known_secret_value_and_a_credential_never_reach_the_line():
    log = "Error: bad token for user: password=hunter2hunter2 and S3NTINEL-value-123 rejected"
    found = se.find(log, secrets={"S3NTINEL-value-123"})
    assert "S3NTINEL" not in found.line and "hunter2" not in found.line


def test_a_line_is_cut_short():
    assert len(se.find("Error: " + "x " * 500).line) <= se.MAX_LINE
