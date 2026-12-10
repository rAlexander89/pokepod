"""Fix memory's view of the fixes Pokepod ran: which one worked before, and the record to keep when one is run."""

from __future__ import annotations

from pokepod.domain.board import fix_memory as memory
from pokepod.domain.workspace.resolution import Action, Candidate, Failure


def fix_key(action: Action) -> str:
    return memory.fix_key("resolved", action.command or action.label, [])


def rank(candidates: list[Candidate], memory_rows: list[dict]) -> list[Candidate]:
    """A fix that worked before comes first. A fix that failed more than it worked comes last. The rest keep their order."""
    good = {r["fix_key"] for r in memory_rows if r["verdict"] == "worked"}
    bad = {r["fix_key"] for r in memory_rows if r["verdict"] == "did_not_work"} - good

    def weight(c: Candidate) -> int:
        key = fix_key(c.action)
        return 0 if key in good else 2 if key in bad else 1
    return sorted(candidates, key=weight)


def worked_before(candidate: Candidate, memory_rows: list[dict]) -> bool:
    key = fix_key(candidate.action)
    return any(r["fix_key"] == key and r["verdict"] == "worked" for r in memory_rows)


def memory_record(failure: Failure, action: Action, worked: bool, at: int) -> dict:
    """A fix-memory record of a fix Pokepod ran. Keyed by the check and the failure's words, never holding a value."""
    summary = f"{failure.check}: {failure.text or failure.kind}"
    rec = memory.make(kind="stuck", role="resolver", stage="resolve", repo="", summary=summary, ask="",
                      evidence="", run_id="", how="resolved", text=action.command or action.label, settings=[],
                      ticket=f"resolve:{failure.check}", at=at)
    rec["verdict"] = "worked" if worked else "did_not_work"
    rec["why"] = "the check passed after it ran" if worked else "the check still failed after it ran"
    rec["flag"] = failure.check
    rec["fingerprint"] = memory.fingerprint("stuck", "resolver", summary)
    return rec


