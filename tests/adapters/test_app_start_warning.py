"""Issue 111: a warning in the log never fails an app that is starting. Fake processes and a fake clock; no real waiting.

The boot log is the one from the issue (`link` in a monorepo started with `sst bind`), whose Datadog sidecar warning says
`... is not set` on every boot and stops nothing.
"""
from pathlib import Path

import pytest

from pokepod.adapters.env import app_start
from pokepod.domain.shared import start_error as se

FIXTURE = Path(__file__).parent.parent / "fixtures" / "rcc_link_boot.log"
WARNING = "WARNING: DD_API_KEY_SECRET_ARN is not set for LoanOfficerEcsStack — deploying without the Datadog sidecar."
URL = "http://127.0.0.1:4412"


class Proc:
    pid = 4242

    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code


class Clock:
    """Time that only moves when the loop sleeps; `at` runs something at a moment (the app starts listening, prints a line)."""

    def __init__(self, log: Path):
        self.now, self.log, self.events = 1000.0, log, []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        for when, what in list(self.events):
            if self.now >= when:
                self.events.remove((when, what))
                what()

    def at(self, seconds, what):
        self.events.append((1000.0 + seconds, what))


def listening_after(clock, seconds):
    def probe():
        if clock.now < 1000.0 + seconds:
            raise ConnectionRefusedError("not yet")
    return probe


def wait(tmp_path, log_text, *, probe, clock=None, timeout=60, proc=None, listeners=None, answers_on=None):
    log = tmp_path / "app.log"
    log.write_text(log_text)
    clock = clock or Clock(log)
    probe = probe(clock) if callable(probe) else probe
    return clock, app_start.wait_for(
        proc or Proc(), URL, command="pnpm exec sst bind", log_path=str(log), timeout=timeout, clock=clock.time,
        sleep=clock.sleep, probe=probe, find_listeners=listeners or (lambda: []), answers_on=answers_on or (lambda p: False))


def fail(tmp_path, log_text, **kw):
    with pytest.raises(app_start.StartFailure) as caught:
        wait(tmp_path, log_text, **kw)
    return caught.value


# --- the finder: a warning is not an error ---------------------------------------------------------------------------

def test_the_datadog_warning_is_no_finding_at_all():
    assert se.find(WARNING) is None and se.fatal(WARNING) is None


def test_the_boot_log_of_the_issue_has_no_finding():
    assert se.find(FIXTURE.read_text()) is None


@pytest.mark.parametrize("line", [
    "WARNING: X_KEY is not set", "WARN: X_KEY is not set", "[WARN] X_KEY is not set", "warning: X_KEY is not set",
    "12:01:02 [warn] X_KEY is not set", "2026-12-10T08:00:00Z WARN X_KEY is not set", "npm warn X_KEY is not set",
    "pnpm WARN X_KEY is not set", "deprecated: X_KEY is not set any more", "Deprecation: X_KEY is not set",
    "INFO X_KEY is not set, using a default", "info: X_KEY is not set", "[info] X_KEY is not set", "DEBUG X_KEY is not set",
    "⚠ X_KEY is not set", "[WARN] Unsupported file type: a.heic"])
def test_a_line_that_opens_with_a_lower_level_never_matches_anything(line):
    assert se.find(line) is None


@pytest.mark.parametrize("line,kind", [
    ("Error: Missing environment variable: ENCOMPASS_INSTANCE", se.MISSING_VAR),
    ("Missing environment variable: ENCOMPASS_INSTANCE", se.MISSING_VAR),
    ("Error: DATABASE_URL is not set", se.MISSING_VAR),
    ("ExpiredToken: The security token included in the request is expired", se.EXPIRED_LOGIN),
    ("Error: listen EADDRINUSE: address already in use :::4412", se.PORT_IN_USE),
    ("ERR_PNPM_NO_SCRIPT Missing script: dev", se.WRONG_SCRIPT)])
def test_a_real_failure_still_matches_after_a_warning(line, kind):
    assert se.find(WARNING + "\n" + line).kind == kind


def test_a_line_that_says_the_app_goes_on_is_not_a_failure_whatever_it_calls_the_lack():
    for line in ("NODE_ENV is not set, defaulting to development", "Error: FEATURE_X is not set (optional), skipping",
                 "Port 4321 is in use, trying 4322 instead.", "Port 5173 is already in use, trying another one..."):
        assert se.find(line) is None and se.fatal(line) is None, line


def test_the_matched_line_says_what_it_was_taken_for():
    found = se.find("Error: Missing environment variable: ENCOMPASS_INSTANCE")
    assert found.label == "missing variable"


# --- waiting: the log never decides while the app may still come up ------------------------------------------------------

def test_the_warning_and_then_a_listening_app_is_a_started_app_and_reports_nothing(tmp_path):
    clock, took = wait(tmp_path, FIXTURE.read_text(), probe=lambda c: listening_after(c, 30))
    assert 30 <= took < 32  # it waited out the slow boot, and said how long it took


def test_a_real_error_in_the_log_does_not_end_the_wait_while_the_app_is_still_printing(tmp_path):
    def probe(clock):
        return listening_after(clock, 40)

    def run():
        log = tmp_path / "app.log"
        log.write_text("Error: Missing environment variable: ENCOMPASS_INSTANCE\n")
        clock = Clock(log)
        for second in range(2, 40, 4):  # the app keeps printing: it is working through its boot
            clock.at(second, lambda: log.open("a").write("still booting\n"))
        return app_start.wait_for(Proc(), URL, command="x", log_path=str(log), timeout=60, clock=clock.time,
                                  sleep=clock.sleep, probe=probe(clock), find_listeners=lambda: [])
    assert run() >= 40


def test_if_the_address_answers_it_started_even_with_a_missing_variable_line_in_the_log(tmp_path):
    clock, took = wait(tmp_path, "Missing environment variable: ENCOMPASS_INSTANCE\n", probe=lambda c: (lambda: None))
    assert took < 1


def test_the_same_warning_with_an_app_that_never_listens_fails_at_the_timeout_as_never_listened(tmp_path):
    err = fail(tmp_path, WARNING + "\n", probe=lambda c: listening_after(c, 10_000), timeout=60)
    assert err.state in ("slow", "silent") and err.exit_code is None and err.finding is None
    assert "never listened at http://127.0.0.1:4412" in str(err)
    assert "The line that says why" not in str(err)  # the warning is not quoted as the cause


def test_a_real_error_and_then_silence_ends_the_wait_with_that_line(tmp_path):
    err = fail(tmp_path, "Error: Missing environment variable: ENCOMPASS_INSTANCE\n", probe=lambda c: listening_after(c, 10_000),
               timeout=300)
    assert err.state == "reported" and err.finding["kind"] == "missing_variable" and err.finding["name"] == "ENCOMPASS_INSTANCE"
    assert "The line that says why: Error: Missing environment variable: ENCOMPASS_INSTANCE" in str(err)
    assert "Matched as: missing variable." in str(err)


def test_an_exit_is_still_a_failure_with_the_real_line_not_the_warning(tmp_path):
    err = fail(tmp_path, WARNING + "\nError: Missing environment variable: ENCOMPASS_INSTANCE\n",
               probe=lambda c: listening_after(c, 10_000), proc=Proc(code=1))
    assert err.state == "exited" and "ENCOMPASS_INSTANCE" in str(err) and "Datadog" in err.tail
    assert err.finding["kind"] == "missing_variable"


@pytest.mark.parametrize("line", ["ExpiredToken: The security token included in the request is expired",
                                  "Error: listen EADDRINUSE: address already in use :::4412"])
def test_an_expired_login_and_a_port_in_use_still_say_so(tmp_path, line):
    err = fail(tmp_path, line + "\n", probe=lambda c: listening_after(c, 10_000), timeout=300)
    assert err.state == "reported" and err.finding["kind"] in ("expired_login", "port_in_use")


def test_a_script_that_prompts_for_input_is_still_asking(tmp_path):
    err = fail(tmp_path, "Enter a stage name: ", probe=lambda c: listening_after(c, 10_000), proc=Proc(code=1))
    assert err.state == "asking"


# --- the port it was given ----------------------------------------------------------------------------------------------

def test_an_app_that_listens_on_another_port_says_so_instead_of_timing_out(tmp_path):
    err = fail(tmp_path, FIXTURE.read_text(), probe=lambda c: listening_after(c, 10_000), timeout=300,
               listeners=lambda: [("*", 13557), ("[::1]", 4321)], answers_on=lambda p: p == 4321)
    assert err.state == "other_port" and "ignored the port it was given" in str(err)
    assert "asked for 4412 and listens on 4321" in str(err) and "sst bind" in err.ask and err.finding["kind"] == "other_port"


def test_a_listener_that_does_not_answer_http_is_not_the_app(tmp_path):
    err = fail(tmp_path, WARNING, probe=lambda c: listening_after(c, 10_000), timeout=40,
               listeners=lambda: [("127.0.0.1", 13557)], answers_on=lambda p: False)
    assert err.state in ("slow", "silent") and err.finding is None


def test_an_app_that_listens_on_ipv6_only_says_127_0_0_1_cannot_reach_it(tmp_path):
    err = fail(tmp_path, WARNING, probe=lambda c: listening_after(c, 10_000), timeout=300, listeners=lambda: [("[::1]", 4412)])
    assert err.state == "other_port" and "IPv6" in str(err) and "--host 127.0.0.1" in err.ask


def test_ports_are_read_from_the_process_and_what_it_started():
    ps = "  10   1  10\n  11  10  10\n  12  11  12\n  99   1  99\n"
    lsof = "p11\nn*:13557\nn127.0.0.1:4412\nn[::1]:4321\n"
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return type("R", (), {"stdout": ps if argv[0] == "ps" else lsof})()
    assert app_start.listeners(10, run=run) == [("*", 13557), ("127.0.0.1", 4412), ("[::1]", 4321)]
    assert calls[1][calls[1].index("-p") + 1] == "10,11,12"  # the group and its descendants, not the unrelated process


def test_nothing_is_claimed_when_the_ports_cannot_be_read():
    def run(argv, **kw):
        raise FileNotFoundError(argv[0])
    assert app_start.listeners(10, run=run) == []
    assert app_start.ignored_port([], 4412) is None
    assert app_start.ignored_port([("*", 4412)], 4412) is None  # listening where it was told: nothing to say
