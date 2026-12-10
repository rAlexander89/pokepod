"""Sharing eval results, one share at a time, only when a person asks.

There is no standing setting and nothing is sent in the background. `preview` builds exactly what a share would send, so
the person can read it first; `share` sends it. Each share gets a one-time anonymous id from the server, takes a token for
each post with it, and ends the id when done, so nothing ties one share to another or to the person. Results that were
shared are marked and are not sent again.
"""

from __future__ import annotations

from typing import Callable

from pokepod.domain.execution import evals


def _unshared(store) -> list[dict]:
    return [r for r in store.results() if r["shared_at"] is None]


def _batches(store) -> list[tuple[list[int], dict]]:
    """(ids, payload) for each post: at most `evals.MAX_RESULTS` runs in one, in the order they were made."""
    found = _unshared(store)
    natures = {c["id"]: c["nature"] for c in store.cases()}
    out = []
    for at in range(0, len(found), evals.MAX_RESULTS):
        chunk = found[at: at + evals.MAX_RESULTS]
        out.append(([r["id"] for r in chunk], evals.public(chunk, natures)))
    return out


def preview(store) -> list[dict]:
    """The posts a share would make: empty when everything has been shared already."""
    return [payload for _, payload in _batches(store)]


def share(*, store, endpoint: str, post: Callable[[str, dict, str, str], None], register: Callable[[str], str],
          get_token: Callable[[str, str], str], deactivate: Callable[[str, str], None],
          now: Callable[[], float]) -> int:
    """Send what `preview` shows. Returns how many runs were sent; raises EvalError, saying why, when it could not."""
    if not endpoint:
        raise evals.EvalError("no server address is set, so there is nowhere to send results")
    batches = _batches(store)
    if not batches:
        return 0
    sent = 0
    try:
        instance = register(endpoint)
    except Exception as e:
        raise evals.EvalError(f"could not reach the server: {e}") from None
    try:
        for ids, payload in batches:
            try:
                post(endpoint.rstrip("/") + "/evals", payload, get_token(endpoint, instance), instance)
            except Exception as e:
                done = f"{sent} run(s) were shared before that. " if sent else ""
                raise evals.EvalError(f"{done}the server did not take the next ones ({e}). Nothing was lost: "
                                      "the rest can be shared again later") from None
            store.mark_shared(ids, int(now()))
            sent += len(ids)
    finally:
        try:
            deactivate(endpoint, instance)  # the id ends with the share
        except Exception:
            pass
    return sent
