"""The update service: what is newer, the plan, doing it step by step, and saying so once. Fake source, install and store."""
import pytest

from pokepod.application.ports.updates import SourceUnavailable
from pokepod.application.workspace.updates import Updates
from pokepod.domain.workspace import update_plan as plans


def row(tag, pre=False, body="- a change"):
    return {"tag_name": tag, "prerelease": pre, "html_url": f"https://example/{tag}", "published_at": "2026-12-10T00:00:00Z", "body": body}


class Source:
    def __init__(self, rows=None, error=""):
        self.rows, self.error, self.calls = rows or [], error, 0

    def fetch(self):
        self.calls += 1
        if self.error:
            raise SourceUnavailable(self.error)
        return self.rows


class Install:
    def __init__(self, info=None, results=None, changelog=""):
        self._info = info or plans.InstallInfo(kind=plans.EDITABLE, root="/code/pokepod", python="/venv/bin/python", ref="main")
        self.results, self.ran, self._changelog = results or {}, [], changelog

    def detect(self):
        return self._info

    def run(self, argv):
        self.ran.append(tuple(argv))
        for needle, answer in self.results.items():
            if needle in " ".join(argv):
                return answer
        return 0, ""

    def changelog(self, root):
        return self._changelog


class Store:
    def __init__(self):
        self.saved, self.notified = None, ""

    def save(self, **kw):
        self.saved = kw

    def last(self):
        return None if self.saved is None else {**self.saved, "notified_tag": self.notified}

    def mark_notified(self, tag):
        self.notified = tag


def make(rows=None, *, current="0.1.0a1", error="", install=None, backup=lambda: "/data/backups/b.tar.gz"):
    notices = []
    svc = Updates(source=Source(rows, error), install=install or Install(), store=Store(), current=lambda: current,
                  clock=lambda: 1000.0, backup=backup, raise_notice=lambda *a, **k: notices.append((a, k)))
    return svc, notices


def test_a_newer_release_is_found_and_remembered():
    svc, _ = make([row("v0.1.0a1", True), row("v0.1.0a2", True)])
    found = svc.check()
    assert found.newer and found.latest.tag == "v0.1.0a2" and found.error == ""
    assert svc.last()["latest_tag"] == "v0.1.0a2" and svc.last()["checked_at"] == 1000


@pytest.mark.parametrize("current, rows, verdict", [
    ("0.1.0a2", [row("v0.1.0a2", True)], "same"),
    ("0.2.0", [row("v0.1.0a2", True)], "older"),
    ("0.1.0a1", [], "none"),
    ("0+unknown", [row("v0.1.0a2", True)], "unknown"),
])
def test_the_verdict_for_the_installed_version(current, rows, verdict):
    assert make(rows, current=current)[0].check().verdict == verdict


def test_offline_is_an_error_in_words_not_an_exception_and_is_remembered():
    svc, _ = make(error="Could not reach github.com (no route). Check the connection; nothing was changed.")
    found = svc.check()
    assert found.error.startswith("Could not reach github.com") and found.verdict == "unknown" and not found.newer
    assert svc.last()["error"] == found.error


def test_a_stable_release_is_offered_before_a_newer_alpha_unless_prereleases_are_asked_for():
    rows = [row("v0.1.0"), row("v0.2.0a1", True)]
    svc, _ = make(rows, current="0.0.9")
    assert svc.check().latest.tag == "v0.1.0" and svc.check(pre=True).latest.tag == "v0.2.0a1"


def test_a_newer_version_is_announced_once_and_never_installs_anything():
    install = Install()
    svc, notices = make([row("v0.1.0a2", True, "- search is faster (#9)\n- a fix (#10)")], install=install)
    found = svc.check()
    assert svc.announce(found) is True
    (kind, source, said), kw = notices[0]
    assert kind == "info" and source == "update" and "0.1.0a2" in said and "0.1.0a1" in said and "search is faster" in said
    assert "pokepod update" in said and kw["href"] == "/settings/updates" and "Nothing was installed" in said
    assert svc.announce(svc.check()) is False and len(notices) == 1  # said once for this version
    assert install.ran == []


def test_a_newer_version_after_the_first_is_announced_again_and_other_verdicts_say_nothing():
    svc, notices = make([row("v0.1.0a2", True)])
    svc.announce(svc.check())
    svc._source.rows = [row("v0.1.0a3", True), row("v0.1.0a2", True)]
    assert svc.announce(svc.check()) is True and len(notices) == 2
    quiet, quiet_notices = make([row("v0.1.0a1", True)])
    assert quiet.announce(quiet.check()) is False and quiet_notices == []


def test_prepare_with_nothing_newer_says_so_and_has_no_plan():
    prepared = make([row("v0.1.0a1", True)])[0].prepare()
    assert "up to date" in prepared.said and prepared.plan.steps == []
    assert "No release has been published" in make([])[0].prepare().said
    assert "Could not look" in make(error="offline")[0].prepare().said


def test_prepare_builds_the_plan_for_the_newer_release():
    prepared = make([row("v0.1.0a2", True)])[0].prepare()
    assert prepared.plan.ok and prepared.plan.target == "v0.1.0a2" and prepared.release.tag == "v0.1.0a2"


def test_to_goes_to_a_tag_without_asking_whether_it_is_newer_and_notes_moving_back():
    svc, _ = make([row("v0.1.0a1", True)], current="0.2.0")
    prepared = svc.prepare(to="0.1.0a1")
    assert prepared.plan.target == "v0.1.0a1" and any("moves back" in n for n in prepared.plan.notes)
    assert "not a release tag" in svc.prepare(to="main").plan.refusals[0]


def test_going_to_a_tag_needs_no_network_when_offline_is_stated():
    svc, _ = make(error="offline")
    prepared = svc.prepare(to="v0.1.0a1", online=False)
    assert prepared.plan.ok and svc._source.calls == 0


def test_a_dirty_checkout_is_refused_and_force_allows_it():
    dirty = Install(plans.InstallInfo(kind=plans.EDITABLE, root="/c", python="/p", ref="main", dirty=True))
    svc, _ = make([row("v0.1.0a2", True)], install=dirty)
    assert not svc.prepare().plan.ok and svc.prepare(force=True).plan.ok


def test_running_the_plan_does_the_steps_in_order_backup_first_and_then_reports_what_changed():
    changelog = "## [0.1.0a2] - 2026-12-20\n- new thing (#5)\n\n## [0.1.0a1] - 2026-12-10\n- old thing\n"
    install = Install(results={"--version": (0, "pokepod 0.1.0a2\n"), "doctor": (0, "all required checks passed.\n")}, changelog=changelog)
    order = []
    svc, _ = make([row("v0.1.0a2", True)], install=install, backup=lambda: order.append("backup") or "/b/x.tar.gz")
    shown = []
    result = svc.run(svc.prepare(), shown.append)
    assert result.ok and result.backup == "/b/x.tar.gz" and order == ["backup"]
    assert [a[:2] for a in install.ran][:2] == [("git", "-C"), ("git", "-C")]
    kinds = [" ".join(a) for a in install.ran]
    assert "fetch --tags" in kinds[0] and "checkout --detach v0.1.0a2" in kinds[1] and "pip install -e /code/pokepod" in kinds[2]
    assert kinds[3:] == ["/venv/bin/python -m pokepod --version", "/venv/bin/python -m pokepod upgrade", "/venv/bin/python -m pokepod doctor"]
    assert [s.name for s in result.changes] == ["0.1.0a2"]  # only what is newer than what was installed
    assert shown.index("-> Back up the database and the config") < shown.index("-> Move the checkout to v0.1.0a2")


def test_a_failing_fatal_step_stops_the_update_and_says_how_to_go_back():
    install = Install(results={"pip install": (1, "ERROR: could not build\nsomething broke\n")})
    svc, _ = make([row("v0.1.0a2", True)], install=install)
    shown = []
    result = svc.run(svc.prepare(), shown.append)
    assert not result.ok and result.failed == "Install the new code" and result.backup == "/data/backups/b.tar.gz"
    assert not any("pokepod upgrade" in " ".join(a) for a in install.ran)  # nothing after the failed step ran
    text = "\n".join(shown)
    assert "FAILED: Install the new code" in text and "something broke" in text
    assert "git -C /code/pokepod checkout main" in text and "pokepod reinstall --restore /data/backups/b.tar.gz" in text


def test_a_backup_that_cannot_be_made_stops_before_anything_moves():
    def broken():
        raise OSError("disk full")
    install = Install()
    svc, _ = make([row("v0.1.0a2", True)], install=install, backup=broken)
    shown = []
    result = svc.run(svc.prepare(), shown.append)
    assert not result.ok and result.failed == "Back up the database and the config" and install.ran == []
    assert any("the backup could not be made (disk full)" in line for line in shown)


def test_the_final_checks_failing_does_not_undo_the_update_but_is_reported():
    install = Install(results={"doctor": (1, "1 check(s) failed.\n")})
    svc, _ = make([row("v0.1.0a2", True)], install=install)
    result = svc.run(svc.prepare(), lambda line: None)
    assert result.ok and not result.doctor_ok


def test_a_failed_fetch_does_not_stop_a_move_to_a_tag_the_checkout_already_has():
    install = Install(results={"fetch --tags": (1, "fatal: unable to access github.com")})
    svc, _ = make([], install=install)
    result = svc.run(svc.prepare(to="v0.1.0a1", online=False), lambda line: None)
    assert result.ok


def test_a_version_that_is_not_the_release_is_said_not_hidden():
    install = Install(results={"--version": (0, "pokepod 0.0.1\n")})
    svc, _ = make([row("v0.1.0a2", True)], install=install)
    shown = []
    assert svc.run(svc.prepare(), shown.append).ok
    assert any("reports 0.0.1, not 0.1.0a2" in line for line in shown)
