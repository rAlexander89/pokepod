"""The one row that remembers the last look for a newer version."""
from pokepod.adapters.persistence.sqlite.update_check import SqliteUpdateCheck
from tests.builders import migrated


def test_nothing_is_remembered_before_the_first_look(tmp_path):
    assert SqliteUpdateCheck(migrated(tmp_path)).last() is None


def test_a_look_replaces_the_last_one_and_the_announced_version_survives_it(tmp_path):
    store = SqliteUpdateCheck(migrated(tmp_path))
    store.save(checked_at=10, current="0.1.0a1", latest_tag="v0.1.0a2", latest_pre=True, error="")
    store.mark_notified("v0.1.0a2")
    store.save(checked_at=20, current="0.1.0a1", latest_tag="v0.1.0a2", latest_pre=True, error="")
    assert store.last() == {"checked_at": 20, "current": "0.1.0a1", "latest_tag": "v0.1.0a2", "latest_pre": True, "error": "",
                            "notified_tag": "v0.1.0a2"}


def test_a_failed_look_is_kept_with_its_words(tmp_path):
    store = SqliteUpdateCheck(migrated(tmp_path))
    store.save(checked_at=5, current="0.1.0a1", latest_tag="", latest_pre=False, error="Could not reach github.com")
    assert store.last()["error"] == "Could not reach github.com" and store.last()["latest_tag"] == ""


def test_a_database_that_has_not_been_upgraded_is_refused_like_every_other_store(tmp_path):
    import sqlite3

    import pytest

    from pokepod.adapters.persistence.sqlite.migrations import NotCurrent
    path = tmp_path / "old.sqlite"
    sqlite3.connect(str(path)).close()
    with pytest.raises(NotCurrent):
        SqliteUpdateCheck(path).last()
