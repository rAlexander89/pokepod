"""The Notifications page: what the engine and its plugins have raised to the user, and what is still open."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from pokepod.bootstrap import Container
from pokepod.entrypoints.web.notice_links import with_link
from pokepod.entrypoints.web.viewmodels.base import ViewModel


@dataclass
class NotificationsViewModel(ViewModel):
    template = "notifications.html"
    active = "notifications"
    notices: list[dict] = field(default_factory=list)

    @classmethod
    def load(cls, container: Container) -> "NotificationsViewModel":
        rows = container.notices().open_notices()
        for row in rows:
            row["when"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(row["created_at"]))
        return cls(notices=[with_link(row) for row in rows])
