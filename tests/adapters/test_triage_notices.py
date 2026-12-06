from pokepod.adapters.persistence.sqlite.notifications import NotificationLog
from pokepod.adapters.persistence.sqlite.schema import upgrade


def test_an_error_notice_records_the_ticket_and_stage_it_came_from(tmp_path):
    db = tmp_path / "pokepod.sqlite"
    upgrade(db)
    log = NotificationLog(db)
    log.raise_notice("error", "qa run", "ABC-1 at ready_for_qa: the qa run failed (exit 1)", ticket="ABC-1",
                     stage="ready_for_qa")
    log.raise_notice("error", "jira.sync", "sync failed", action="jira.sync")
    notices = {n["source"]: n for n in log.open_notices()}
    assert (notices["qa run"]["ticket"], notices["qa run"]["stage"]) == ("ABC-1", "ready_for_qa")
    assert (notices["jira.sync"]["ticket"], notices["jira.sync"]["stage"]) == ("", "")
