"""Sharing eval results, one share at a time, only when a person asks.

There is no standing setting and nothing is sent in the background. `preview` builds exactly what a share would send, so
the person can read it first; `share` sends it. Each share gets a one-time anonymous id from the server, takes a token for
each post with it, and ends the id when done, so nothing ties one share to another or to the person. Results that were
shared are marked and are not sent again.
"""

from __future__ import annotations

from typing import Callable

from pokepod.domain.execution import evals, paired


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


def _paired_batches(paired_store, version: str) -> list[tuple[list[int], dict]]:
    """(ids, payload) for each post of paired runs that finished and were not shared: at most `paired.MAX_BATCH` in one."""
    if paired_store is None:
        return []
    found = [p for p in paired_store.all()
             if p["shared_at"] is None and p["status"] == "done" and all(p["arms"].get(a, {}).get("metrics") for a in paired.ARMS)]
    found.sort(key=lambda p: p["id"])
    return [([p["id"] for p in chunk[:paired.MAX_BATCH]], paired.public(chunk, version))
            for chunk in (found[at: at + paired.MAX_BATCH] for at in range(0, len(found), paired.MAX_BATCH))]


def preview(store, paired_store=None, version: str = "") -> list[dict]:
    """The posts a share would make: empty when everything has been shared already. Paired runs come after the eval runs."""
    return [payload for _, payload in _batches(store)] + [payload for _, payload in _paired_batches(paired_store, version)]


def paired_count(paired_store, version: str = "") -> int:
    """How many paired runs a share would send."""
    return sum(len(ids) for ids, _ in _paired_batches(paired_store, version))


def _missing(e: Exception) -> bool:
    """The server has no such address (yet): an answer of 404."""
    return getattr(e, "code", None) == 404


def share(*, store, endpoint: str, post: Callable[[str, dict, str, str], None], register: Callable[[str], str],
          get_token: Callable[[str, str], str], deactivate: Callable[[str, str], None],
          now: Callable[[], float], paired_store=None, version: str = "", report: dict | None = None) -> int:
    """Send what `preview` shows. Returns how many runs were sent; raises EvalError, saying why, when it could not.

    Paired runs go to their own address on the server. A server that does not have it yet (404) is not an error: the paired runs
    stay unshared, `report["paired_unavailable"]` says so, and everything else goes as before."""
    if not endpoint:
        raise evals.EvalError("no server address is set, so there is nowhere to send results")
    batches = _batches(store)
    paired_batches = _paired_batches(paired_store, version)
    if not batches and not paired_batches:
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
        for ids, payload in paired_batches:
            try:
                post(endpoint.rstrip("/") + "/paired", payload, get_token(endpoint, instance), instance)
            except Exception as e:
                if _missing(e):  # the server does not take paired runs yet: keep them, and say so
                    if report is not None:
                        report["paired_unavailable"] = True
                    break
                done = f"{sent} run(s) were shared before that. " if sent else ""
                raise evals.EvalError(f"{done}the server did not take the next paired runs ({e}). Nothing was lost: "
                                      "the rest can be shared again later") from None
            paired_store.mark_shared(ids, int(now()))
            sent += len(ids)
    finally:
        try:
            deactivate(endpoint, instance)  # the id ends with the share
        except Exception:
            pass
    return sent
