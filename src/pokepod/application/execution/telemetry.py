"""Sending finished predictions, only with the person's consent and only what `telemetry_payload` builds.

Nothing is sent unless the person said yes and a server address is set. Only tickets that finished after they said yes are
sent, so agreeing does not hand over what happened before. A send that fails is tried again later; one the server refuses is
dropped, so it cannot hold up the ones behind it.

The server takes a record only with a token it handed out to this copy. The first time there is something to share, the
copy gets a random id; a token is asked for with it as soon as there is a prediction, and again at send time if that did not
work. Every failure here is silent: nothing a person does waits on any of it.
"""

from __future__ import annotations

from typing import Callable

from pokepod.domain.execution import prediction as rules

PER_PASS = 20


def send_pending(*, store, consent: str, consented_at: int, endpoint: str, post: Callable[[str, dict, str, str], None],
                 now: Callable[[], float], get_token: Callable[[str, str], str], register: Callable[[str], str]) -> int:
    if consent != "yes" or not endpoint:
        return 0  # nothing is asked of the server either
    unreachable = registered = False

    def instance(again: bool = False) -> str:
        nonlocal registered
        held = "" if again else store.instance_id()
        if held:
            return held
        registered = True
        value = register(endpoint)
        store.set_instance_id(value)
        return value

    def token_for(row: dict) -> str:
        nonlocal unreachable
        if unreachable:
            return ""  # one try a pass: a server that is down is not asked again for each record
        try:
            try:
                token = get_token(endpoint, instance())
            except rules.TelemetryRejected:  # the server does not know this id any more: one new one a pass, no more
                if registered:
                    raise
                token = get_token(endpoint, instance(again=True))
        except Exception:
            unreachable = True
            return ""
        store.update(row["id"], telemetry_token=token)
        return token

    for row in store.open_rows():
        if not row["telemetry_token"]:
            token_for(row)
    sent = 0
    for row in store.with_outcome("merged", "closed", "abandoned", "replaced"):  # a plan redone says something too
        if row["telemetry_sent_at"] or (row["closed_at"] or 0) < consented_at:
            continue
        try:
            payload = rules.telemetry_payload(row)
        except Exception:
            continue  # one unreadable record does not hold up the ones behind it
        kept = row["telemetry_token"]
        token = kept or token_for(row)
        if not token:
            continue  # tried again on a later pass
        try:
            try:
                post(endpoint, payload, token, store.instance_id())  # raises when it could not be delivered
            except rules.TelemetryRejected:
                token = token_for(row) if kept else ""  # a token kept a long time may have run out
                if not token:
                    raise
                post(endpoint, payload, token, store.instance_id())
        except rules.TelemetryRejected:
            if not unreachable:
                store.update(row["id"], telemetry_sent_at=-1)
            continue
        store.update(row["id"], telemetry_sent_at=int(now()), telemetry_token="")
        sent += 1
        if sent >= PER_PASS:
            break
    return sent
