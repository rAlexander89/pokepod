"""Sending finished predictions, only with the person's consent and only what `telemetry_payload` builds.

Nothing is sent unless the person said yes and a server address is set. Only tickets that finished after they said yes are
sent, so agreeing does not hand over what happened before. A send that fails is tried again later.
"""

from __future__ import annotations

from typing import Callable

from pokepod.domain.execution import prediction as rules

PER_PASS = 20


def send_pending(*, store, consent: str, consented_at: int, endpoint: str, post: Callable[[str, dict], None],
                 now: Callable[[], float]) -> int:
    if consent != "yes" or not endpoint:
        return 0
    sent = 0
    for row in store.with_outcome("merged", "closed", "abandoned", "replaced"):  # a plan redone says something too
        if row["telemetry_sent_at"] or (row["closed_at"] or 0) < consented_at:
            continue
        post(endpoint, rules.telemetry_payload(row))  # raises when it could not be delivered: nothing is marked
        store.update(row["id"], telemetry_sent_at=int(now()))
        sent += 1
        if sent >= PER_PASS:
            break
    return sent
