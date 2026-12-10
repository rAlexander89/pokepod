"""Resolving a failed setup step or check: investigate, diagnose, propose, and run the fix only when the person presses the button.

One service for the web pages, `pokepod doctor --fix` and the flag cards, so they cannot behave differently:

- **Investigating is read-only.** The probes are a short allow-list of commands that only report; the investigator agent, when
  there is one, holds read tools only. Nothing is written or installed until a button is pressed.
- **A fix runs on a press, with its exact command shown first.** A command that could delete, push, merge, use `sudo` or change
  a credential needs its own, separate confirm; `sudo`, `curl` and `ssh` are never run as a fix.
- **After a fix, the check runs again.** It passing resolves the failure and keeps the fix in memory as one that worked. It failing
  again investigates again with the new output and what was tried, and never offers the same fix twice.
- **Nothing here holds a secret.** Failure words, output and what the person typed are redacted; a secret is only ever a name.
"""

from __future__ import annotations

from typing import Callable

from pokepod.application.ports.resolution import FixRunner, Investigator, Probe, ResolutionStore
from pokepod.application.workspace import resolution_memory as memo
from pokepod.domain.workspace import resolution as res
from pokepod.domain.workspace import resolve_evidence as evidence
from pokepod.domain.workspace import resolvers
from pokepod.domain.workspace.resolution import Failure, Proposal, Tried
from pokepod.domain.shared.redaction import redact


class ResolutionError(ValueError):
    """Said to the person: why a button did nothing."""


class ResolutionService:
    def __init__(self, *, store: ResolutionStore, probe: Probe, runner: FixRunner, recheck: Callable[[Failure], list[Failure]],
                 clock: Callable[[], float], memory=None, investigator: Investigator | None = None,
                 extra_facts: Callable[[Failure], dict] = lambda f: {}, apply_setting: Callable[[tuple], None] = lambda pairs: None):
        self._store, self._probe, self._runner, self._recheck = store, probe, runner, recheck
        self._clock, self._memory, self._investigator = clock, memory, investigator
        self._extra, self._apply = extra_facts, apply_setting

    # --- looking ----------------------------------------------------------------------------------------------------

    def _row(self, failure: Failure) -> dict:
        row = self._store.get(failure.id)
        if row is None:
            row = {"id": failure.id, "check_id": failure.check, "kind": failure.kind, "subject": failure.subject,
                   "failure": failure.text, "status": res.OPEN, "tried": [], "suggestion": "", "current": None, "waits": 0,
                   "updated": int(self._clock())}
        elif row["status"] == res.RESOLVED:  # it came back: a new failure with a fresh history
            row.update(status=res.OPEN, tried=[], suggestion="", current=None, waits=0, failure=failure.text)
        return row

    def _facts(self, failure: Failure, row: dict | None = None) -> dict:
        facts: dict = {}
        for name, argv in evidence.plan(failure):
            if not evidence.allowed(argv):  # a plan that is not read-only is a bug, and is not run
                continue
            try:
                got = self._probe(argv)
            except Exception as e:
                got = {"code": 1, "out": f"could not run: {e}"}
            facts[name] = {"code": got.get("code", 1), "out": res.output_of(got.get("out", ""))[:400]}
        try:
            facts.update(self._extra(failure) or {})
        except Exception:
            pass
        if row and row["tried"]:
            facts["last_output"] = row["tried"][-1].get("output", "")
        return facts

    def _tried(self, row: dict) -> list[Tried]:
        return [Tried(**t) for t in row["tried"]]

    def _memory_rows(self, failure: Failure) -> list[dict]:
        try:
            return self._memory.resolutions(failure.check, failure.text or failure.kind) if self._memory else []
        except Exception:
            return []

    def proposal(self, failure: Failure) -> Proposal:
        """What to show for this failure now: the diagnosis, the one action, what was already tried. Read-only."""
        row = self._row(failure)
        out = self._build(failure, row)
        self._store.put(row)
        return out

    def _build(self, failure: Failure, row: dict) -> Proposal:
        tried, facts = self._tried(row), self._facts(failure, row)
        remembered = self._memory_rows(failure)
        chosen, source = None, "rules"
        if row.get("current"):  # an answer worked out from what the person said is kept until it is tried
            kept = res.candidate_from(row["current"])
            if kept and res.unused([kept], tried):
                chosen, source = kept, "investigator" if self._investigator else "rules"
        if chosen is None and row["suggestion"]:
            chosen = self._from_person(failure, facts, tried, row["suggestion"])
            source = "investigator" if self._investigator else "rules"
            row["current"] = res.candidate_dict(chosen)
        if chosen is None:
            left = res.unused(memo.rank(resolvers.candidates(failure, facts), remembered), tried)
            if left:
                chosen = left[0]
                if memo.worked_before(chosen, remembered):
                    source = "memory"
            elif self._investigator:
                chosen = self._ask_investigator(failure, facts, tried, "")
                source = "investigator"
                row["current"] = res.candidate_dict(chosen)
            else:
                chosen = res.nothing_left(failure, tried)
        known = "This fix worked the last time this failure came up." if source == "memory" else ""
        return Proposal(failure, chosen.diagnosis, chosen.action, tried, row["suggestion"], known, row["status"], source)

    def _ask_investigator(self, failure, facts, tried, suggestion) -> res.Candidate:
        try:
            found = self._investigator.investigate(failure, facts, tried, suggestion)
            fresh = res.unused([c for c in found if not (c.action.runnable and res.never(c.action.argv))], tried)
            if fresh:
                return fresh[0]
        except Exception:
            pass
        return res.from_suggestion(failure, suggestion, tried) if suggestion else res.nothing_left(failure, tried)

    def _from_person(self, failure, facts, tried, text) -> res.Candidate:
        if self._investigator is None:
            return res.from_suggestion(failure, text, tried)
        return self._ask_investigator(failure, facts, tried, text)

    # --- the person's choices ---------------------------------------------------------------------------------------

    def suggest(self, failure: Failure, text: str) -> Proposal:
        """"Suggest a different way": the words go to the investigator, which replans around them. They are shown back, redacted."""
        said = res.clip(redact(text), res.MAX_TEXT)
        if not said:
            raise ResolutionError("Type what you would like Pokepod to try instead.")
        row = self._row(failure)
        row["suggestion"], row["current"] = said, None
        row["updated"] = int(self._clock())
        out = self._build(failure, row)
        self._store.put(row)
        return out

    def skip(self, failure: Failure) -> None:
        """"Skip for now": nothing runs. The failure stays on the list."""
        row = self._row(failure)
        row["status"], row["updated"] = res.SKIPPED, int(self._clock())
        self._store.put(row)

    def show(self, failure: Failure) -> str:
        """"Show me the command": the exact command, to copy and run yourself. Runs nothing."""
        return self.proposal(failure).action.command

    # --- running a fix -----------------------------------------------------------------------------------------------

    def run(self, failure: Failure, confirmed: bool = False) -> dict:
        """The person pressed Run this fix. Returns {ok, message, output, needs_confirm, waiting, proposal}."""
        row = self._row(failure)
        proposal = self._build(failure, row)
        action = proposal.action
        if not action.runnable:
            raise ResolutionError("This one is for you to do: Pokepod has no command it can run for it.")
        if action.argv and res.never(action.argv):
            raise ResolutionError(f"`{action.argv[0]}` is never run as a fix. Run it yourself if you mean to.")
        risk = action.risk
        if risk and not confirmed:
            return {"ok": False, "needs_confirm": risk, "message": "", "output": "", "waiting": False, "proposal": proposal}
        now = int(self._clock())
        if action.kind == res.SETTING:
            try:
                self._apply(action.setting)
                code, out = 0, "Changed: " + ", ".join(f"{k} = {v}" for k, v in action.setting)
            except Exception as e:
                code, out = 1, f"could not change it: {e}"
        elif action.kind == res.START:
            got = self._runner.start(action.argv)
            code, out = got.get("code", 1), got.get("out", "")
        else:
            got = self._runner.run(action.argv)
            code, out = got.get("code", 1), got.get("out", "")
        out = res.output_of(out)
        entry = Tried(action.id, action.label, action.command, "could not run" if code else "started", out, now)
        row["tried"].append(entry.__dict__)
        row["updated"], row["waits"], row["current"], row["suggestion"] = now, 0, None, ""  # what they said was used by this fix
        if code:
            row["tried"][-1]["outcome"] = "could not run"
            self._store.put(row)
            return {"ok": False, "message": f"It did not run: {res.clip(out, 300)}", "output": out, "waiting": False,
                    "proposal": self._build(failure, row), "needs_confirm": ""}
        if action.kind == res.START:  # the person does the next part; the check runs when they say so
            self._store.put(row)
            return {"ok": True, "message": "Started. " + " ".join(action.steps), "output": out, "waiting": True,
                    "proposal": self._build(failure, row), "needs_confirm": ""}
        return self._after(failure, row, action, out)

    def check_again(self, failure: Failure) -> dict:
        """The person says they did their part (or fixed it themselves): run the check again."""
        row = self._row(failure)
        started = [t for t in row["tried"] if t["outcome"] == "started"]
        action = None
        if started:
            last = started[-1]
            action = next((c.action for c in resolvers.candidates(failure, {}) if c.action.id == last["action_id"]), None)
        out = self._after(failure, row, action, "", person_part=bool(started))
        return out

    def _after(self, failure: Failure, row: dict, action, output: str, person_part: bool = False) -> dict:
        """Re-run the check. Passing resolves it and is kept in memory; failing investigates again with what was tried."""
        now = int(self._clock())
        try:
            left = self._recheck(failure)
        except Exception as e:  # inconclusive: neither a pass nor a failure of the fix, and said so
            row["updated"] = now
            self._store.put(row)
            why = res.clip(redact(str(e)), 200)
            return {"ok": False, "message": f"The check could not run again: {why}. Fix that, then press Check again.",
                    "output": output, "waiting": False, "needs_confirm": "", "proposal": self._build(failure, row)}
        # the check still finds something of the same kind of thing (a fix may change which of its kinds it is)
        still = [f for f in left if f.check == failure.check and (f.subject == failure.subject or failure.check.startswith("prereq_"))]
        last = row["tried"][-1] if row["tried"] else None
        if not still:
            if last and last["outcome"] == "started":  # only a fix Pokepod ran is credited; one the person made is not
                last["outcome"] = "fixed"
            row["status"], row["updated"], row["current"], row["waits"] = res.RESOLVED, now, None, 0
            self._store.put(row)
            if last and action is not None and self._memory:
                self._remember(failure, action, True, now)
            return {"ok": True, "message": "Checked again: it passes.", "output": output, "waiting": False, "needs_confirm": "",
                    "proposal": None}
        if person_part and last and last["outcome"] == "started" and row["waits"] < 1:
            row["waits"] += 1  # the first check after a sign-in the person may not have finished: no penalty
            row["updated"] = now
            self._store.put(row)
            return {"ok": False, "message": "Not yet. If you have not finished the steps, finish them and press Check again.",
                    "output": output, "waiting": True, "needs_confirm": "", "proposal": self._build(failure, row)}
        if last and last["outcome"] == "started":
            last["outcome"] = "still failing"
            last["output"] = res.output_of(still[0].text or output)
        if last and self._memory and action is not None:
            self._remember(failure, action, False, now)
        row["updated"], row["current"], row["waits"] = now, None, 0
        again = self._row_with(failure, row, still[0])
        self._store.put(row)
        return {"ok": False, "message": "Checked again: it still fails. Here is what Pokepod would try next.",
                "output": output or still[0].text, "waiting": False, "needs_confirm": "", "proposal": again}

    def _row_with(self, failure: Failure, row: dict, newer: Failure) -> Proposal:
        """Investigate again, with the newest words of the failure in view (the old row's history stays)."""
        row["failure"] = newer.text
        return self._build(failure, row)

    def _remember(self, failure: Failure, action, worked: bool, now: int) -> None:
        try:
            self._memory.record_resolution(memo.memory_record(failure, action, worked, now))
        except Exception:
            pass  # memory is a help: a fix that ran is not undone because it could not be written down

    # --- reading ----------------------------------------------------------------------------------------------------

    def briefing(self, failure: Failure) -> dict:
        """What an investigator reads first: the failure, what the read-only probes found, what was tried and how it ended, and the
        person's own words. Data for it to learn from. Holds no secret: everything in it was redacted when it was made."""
        row = self._row(failure)
        return {"failure": {"check": failure.check, "kind": failure.kind, "text": failure.text, "subject": failure.subject},
                "facts": self._facts(failure, row),
                "tried": [{"label": t.label, "command": t.command, "outcome": t.outcome, "output": t.output} for t in self._tried(row)],
                "person_said": row["suggestion"],
                "rules_offered": [{"label": c.action.label, "command": c.action.command, "kind": c.action.kind}
                                  for c in resolvers.candidates(failure, self._facts(failure, row))]}

    def status(self, failure: Failure) -> str:
        row = self._store.get(failure.id)
        return row["status"] if row else res.OPEN

    def history(self, failure: Failure) -> list[Tried]:
        row = self._store.get(failure.id)
        return self._tried(row) if row else []
