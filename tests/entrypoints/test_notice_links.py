import pytest

from pokepod.adapters.persistence.sqlite.notifications import NotificationLog
from pokepod.application.plugins.registry import RegistrationError
from pokepod.entrypoints.web.notice_links import destination, with_link
from tests.builders import make_container, migrated


@pytest.mark.parametrize("href", ["https://evil.example/x", "//evil.example", "javascript:alert(1)", "/\\evil.example", "pr-reviews/1"])
def test_a_notice_cannot_lead_off_this_app(tmp_path, href):
    log = NotificationLog(migrated(tmp_path))
    with pytest.raises(ValueError, match="a page of this app"):
        log.raise_notice("info", "x", "ready", href=href)
    assert log.open_notices() == []


def test_a_plugin_s_off_site_link_is_refused(tmp_path):
    from pokepod.application.plugins.registry import PluginHost
    container = make_container(tmp_path)
    host = PluginHost("a/b", container.plugins.registry)
    with pytest.raises(RegistrationError, match="a page of this app"):
        host.notify("info", "ready", href="https://evil.example")


def test_a_ticket_notice_opens_its_ticket_and_only_a_problem_jumps_to_the_panel():
    base = {"id": 1, "href": "", "link_text": "", "ticket": "ABC-1"}
    assert with_link({**base, "kind": "error"})["open"] == {"href": "/notices/1/open", "text": "Open ticket"}
    assert destination({**base, "kind": "error"})[0] == "/sprints/ticket/ABC-1#needs-you"
    assert with_link({**base, "kind": "info"})["open"] == {"href": "/notices/1/open", "text": "Open ticket"}
    assert with_link({**base, "kind": "info"})["anchor"] == ""
    assert with_link({**base, "kind": "info", "ticket": ""})["open"] is None
