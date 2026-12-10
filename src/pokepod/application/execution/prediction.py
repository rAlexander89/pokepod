"""Token predictions over the board: take one in, choose the model each run gets, and grade a ticket when it ends.

The prediction agent only picks from the lists and writes numbers and a few sentences. Which runs count, what they used,
and how far off the prediction was are all worked out here from the run records.
"""

from __future__ import annotations

import json
from typing import Callable

from pokepod.application.board.tickets import TicketCommands
from pokepod.application.delivery.plan import PLAN_ROLES, plan_authors
from pokepod.application.ports.board import BoardQueries
from pokepod.domain.delivery import review
from pokepod.domain.execution import prediction as rules
from pokepod.domain.execution.prediction import PredictionError

ROLE = "estimator"
SWITCH = "model_switch"          # a note: {from, to, reason, prediction}
PLAN_MODEL = "plan_model"        # a note: the model staff plans this round on
EXPLAIN_TRIED = "estimate_explain"  # a note: the explanation run was started for this row, so it is not started again
SET_UP_ROLES = ("product", "staff", "dev", "pr_review", "perf_review", "qa", "pr_agent", ROLE)


class Predictions:
    def __init__(self, *, store, commands: TicketCommands, queries: BoardQueries, prompts, clock: Callable[[], float],
                 default_model: str = "", enabled: bool = True, plan_approval: bool = True, guardrails: dict | None = None,
                 rotate: bool = True):
        self._rotate = rotate
        self._store = store
        self._commands = commands
        self._queries = queries
        self._prompts = prompts
        self._clock = clock
        self._default = default_model
        self.enabled = enabled
        self._plan_approval = plan_approval
        self._guardrails = dict(guardrails or {})

    # --- models ------------------------------------------------------------------------------

    def _agent_models(self, role: str) -> tuple[str, tuple[str, ...]]:
        read = getattr(self._prompts, "models", None)
        if read is None:
            return "", ()
        try:
            default, allowed = read(role)
        except FileNotFoundError:
            return "", ()
        return default, tuple(allowed)

    def allowed(self, role: str) -> tuple[str, ...]:
        """The models a person checked for the agent. With none checked: its own model, or the published ones."""
        default, allowed = self._agent_models(role)
        if allowed:
            return allowed
        return tuple(dict.fromkeys([m for m in (default, self._default) if m] + list(rules.MODELS)))

    def model_for(self, role: str, key: str) -> str:
        """The model a run of `role` on `key` starts with. Dev takes, in order: its last switch, the person's choice, the
        prediction agent's choice, then what every role takes: the agent's own model, else the workflow's."""
        default, checked = self._agent_models(role)
        if str(role) == "staff" and self.enabled:
            return self.planning_model(key)
        wanted = []
        if str(role) == "dev" and self.enabled:
            row = self._store.open_row(key)
            if row:
                switches = self.switches(key, row["id"])
                wanted = [switches[-1]["to"] if switches else "", row["chosen_model"], row["dev_model"]]
        return rules.pick_model(*wanted, default, allowed=checked, fallback=self._default)

    def planning_model(self, key: str) -> str:
        """The model staff plans on. It stays the same for a whole planning round, so a plan is one model's work. With
        rotation on, each new round takes the next of opus, sonnet and haiku (of the ones checked for staff); with it off,
        staff's own model, else opus."""
        chosen = self._round_model(key)
        if chosen:
            return chosen
        default, checked = self._agent_models("staff")
        if not self._rotate:
            return rules.pick_model(default, rules.PLAN_ROTATION[0], allowed=checked, fallback=self._default)
        pool = [m for m in rules.PLAN_ROTATION if not checked or m in checked] or list(checked)
        return pool[self._store.count_notes(PLAN_MODEL) % len(pool)]

    def _round_model(self, key: str) -> str:
        """The model this planning round already started on; "" once the plan left refinement."""
        model = ""
        for event in self._commands.history(key):  # oldest first
            if event.kind == PLAN_MODEL:
                model = event.detail
            elif event.kind == "stage" and event.from_value == "in_refinement":
                model = ""
        return model

    def starting(self, role: str, key: str) -> str:
        """The model a run is about to start on. A planning round's model is written down the first time staff runs."""
        model = self.model_for(role, key)
        if str(role) == "staff" and self.enabled and not self._round_model(key):
            self._commands.record_note(key, "harness", PLAN_MODEL, model)
        return model

    def _plan_model_of(self, key: str) -> str:
        notes = self._commands.notes(key, PLAN_MODEL)  # newest first
        return notes[0] if notes else ""

    def _planning_used(self, key: str) -> dict:
        """What product and staff used on this plan: their runs since the previous prediction."""
        previous = self._store.latest(key)
        totals: dict[str, dict] = {}
        for run in self._store.runs_since(key, previous["from_run"] if previous else 0):
            if run["role"] not in PLAN_ROLES or run["model"] is None:
                continue
            entry = totals.setdefault(run["model"], {"model": run["model"], **{k: 0 for k in rules.KINDS}})
            for kind in rules.KINDS:
                entry[kind] += run[kind] or 0
        detail = self._queries.ticket_detail(key) or {"comments": []}
        plans = [c.get("body") or "" for c in detail["comments"] if c.get("author") == "staff"]  # oldest first
        return {"tokens": list(totals.values()), "characters": len(plans[-1]) if plans else 0}

    def brief(self, role: str, key: str) -> str:
        """What the task says beyond the ticket: for the prediction agent, which job and with what; for dev, its model."""
        if str(role) == "dev":
            others = [m for m in self.allowed("dev") if m != self.model_for("dev", key)]
            return (f"\n\nYou are running on {rules.label(self.model_for('dev', key))}. With switch_model you may change to: "
                    f"{', '.join(others)}.") if others else ""
        if str(role) != ROLE:
            return ""
        row = self._store.latest(key)
        if row and row["outcome"] in ("merged", "closed"):
            return ("\n\nJob 2: explain this finished ticket, then call explain_outcome.\n" + json.dumps(
                {"outcome": row["outcome"], "nature": row["nature"], "area": row["area"], "predicted": row["prediction"],
                 "actual": row["result"], "difference_tokens": row["difference"],
                 "difference_percent": row["difference_pct"], "model_switches": self.switches(key, row["id"])}))
        runs_on = {r: rules.label(self.model_for(r, key)) for r in SET_UP_ROLES if r not in ("product", "staff", "dev", ROLE)}
        return ("\n\nJob 1: predict this planned ticket, then call record_prediction.\n"
                f"The plan was written on {rules.label(self._plan_model_of(key))}.\n"
                f"Models you may choose for Dev: {', '.join(self.allowed('dev'))}.\n"
                f"The other roles run on: {json.dumps(runs_on)}.")

    # --- dev changes model -------------------------------------------------------------------

    def switches(self, key: str, row_id: int | None = None) -> list[dict]:
        out = []
        for note in reversed(self._commands.notes(key, SWITCH)):  # oldest first
            data = json.loads(note)
            if row_id is None or data.get("prediction") == row_id:
                out.append(data)
        return out

    def switch(self, key: str, to: str, reason: str) -> dict:
        row = self._store.open_row(key)
        row_id = row["id"] if row else 0
        current = self.model_for("dev", key) if row else self._last_switch_or_default(key)
        allowed = self.allowed("dev")
        if to not in allowed:
            raise PredictionError(f"{to!r} is not one of the models allowed for dev: {', '.join(allowed)}")
        if to == current:
            raise PredictionError(f"this run is already on {to}")
        if len(self.switches(key, row_id)) >= rules.MAX_SWITCHES:
            raise PredictionError(f"dev has already changed model {rules.MAX_SWITCHES} times on this ticket; flag it "
                                  "needs-human and say what is hard")
        self._commands.record_note(key, "dev", SWITCH, json.dumps(
            {"from": current, "to": to, "reason": reason[:rules.MAX_TEXT], "prediction": row_id}))
        return {"switched_to": to, "next": "End your run now: leave a comment saying where you got to. A new dev run "
                                           "starts on that model in the same worktree."}

    def _last_switch_or_default(self, key: str) -> str:
        switches = self.switches(key, 0)
        return switches[-1]["to"] if switches else self.model_for("dev", key)

    # --- the prediction ----------------------------------------------------------------------

    def _plan_at(self, key: str) -> int:
        detail = self._queries.ticket_detail(key) or {"comments": []}
        authors = plan_authors(detail["comments"])
        return max((c.get("created_at") or 0 for c in detail["comments"] if c.get("author") in authors), default=0)

    def needs_prediction(self, key: str) -> bool:
        """A finished plan with no prediction for it: waiting for approval, or on its way to dev when nobody approves."""
        if not self.enabled:
            return False
        ticket = self._commands.get(key)
        ready = ("plan_review",) if self._plan_approval else ("plan_review", "ready_for_dev")
        if ticket is None or str(ticket.stage) not in ready:
            return False
        plan_at = self._plan_at(key)
        row = self._store.open_row(key)
        return plan_at > 0 and (row is None or row["plan_at"] != plan_at)

    def setup(self) -> dict:
        """What was in force, so a later change to an agent or a guardrail can be told apart."""
        agents = {}
        for role in SET_UP_ROLES:
            version = getattr(self._prompts, "version", None)
            try:
                number = version(role) if version else None
            except FileNotFoundError:
                continue
            default, _ = self._agent_models(role)
            agents[role] = {"version": number, "model": default or self._default}
        return {"agents": agents, "guardrails": self._guardrails}

    def record(self, key: str, *, nature: str, area: str, dev_model: str, tokens, reasoning: str) -> dict:
        if nature not in rules.NATURES:
            raise PredictionError(f"nature must be one of: {', '.join(rules.NATURES)}")
        if area not in rules.AREAS:
            raise PredictionError(f"area must be one of: {', '.join(rules.AREAS)}")
        allowed = self.allowed("dev")
        if dev_model not in allowed:
            raise PredictionError(f"dev_model must be one of the models allowed for dev: {', '.join(allowed)}")
        if not str(reasoning).strip():
            raise PredictionError("say why: the reasoning is what a person reads before approving")
        cleaned = rules.clean_tokens(tokens)
        planning, plan_model = self._planning_used(key), self._plan_model_of(key)  # before the old row is closed
        previous = self._store.open_row(key)
        if previous:
            self._close(previous, "replaced")
        self._store.add(key=key, nature=nature, area=area, dev_model=dev_model, setup=self.setup(),
                        plan_model=plan_model, planning=planning,
                        prediction={"tokens": cleaned, "reasoning": str(reasoning).strip()[:rules.MAX_TEXT]},
                        plan_at=self._plan_at(key), at=int(self._clock()))
        row = self._store.latest(key)
        return {"version": row["version"], "counted_tokens": rules.counted(cleaned)}

    def choose(self, key: str, model: str) -> None:
        """The person's choice of dev model, made when they approve the plan."""
        row = self._store.open_row(key)
        if row is None or not model:
            return
        if model not in self.allowed("dev"):
            raise PredictionError(f"{model!r} is not one of the models allowed for dev")
        self._store.update(row["id"], chosen_model="" if model == row["dev_model"] else model)

    def current(self, key: str) -> dict | None:
        return self._store.latest(key)

    def history(self, nature: str = "", limit: int = 20) -> list[dict]:
        """Finished rows for the prediction agent to calibrate on, newest first, those of one nature first."""
        rows = [r for r in self._store.newest(200) if r["outcome"] in ("merged", "closed", "abandoned")]
        rows.sort(key=lambda r: r["nature"] != nature)
        return [{"nature": r["nature"], "area": r["area"], "outcome": r["outcome"], "dev_model": r["dev_model"],
                 "planned_on": r["plan_model"],
                 "predicted": r["prediction"].get("tokens"), "actual": r["result"].get("tokens"),
                 "difference_percent": r["difference_pct"], "sent_back": r["result"].get("sent_back"),
                 "model_switches": r["result"].get("switches"), "why": r["result"].get("explanation", "")}
                for r in rows[:limit]]

    # --- grading -----------------------------------------------------------------------------

    def actual(self, row: dict) -> dict:
        """What the runs since this prediction used. The prediction agent's own runs are counted apart."""
        totals: dict[tuple, dict] = {}
        by_role: dict[tuple, dict] = {}
        runs = unmeasured = own = 0
        for run in self._store.runs_since(row["ticket_key"], row["from_run"]):
            if run["role"] == ROLE:
                own += sum(run[k] or 0 for k in rules.COUNTED)
                continue
            runs += 1
            if run["model"] is None:
                unmeasured += 1
                continue
            for table, name, extra in ((totals, (run["model"],), {}), (by_role, (run["role"], run["model"]), {"role": run["role"]})):
                entry = table.setdefault(name, {**extra, "model": run["model"], **{k: 0 for k in rules.KINDS}})
                for kind in rules.KINDS:
                    entry[kind] += run[kind] or 0
        switches = self.switches(row["ticket_key"], row["id"])
        return {"tokens": list(totals.values()), "by_role": list(by_role.values()), "runs": runs,
                "unmeasured_runs": unmeasured, "predictor_tokens": own, "switches": len(switches),
                "dev_model": switches[-1]["to"] if switches else row["chosen_model"] or row["dev_model"],
                "sent_back": self._store.sent_back_since(row["ticket_key"], row["from_event"])}

    def _close(self, row: dict, outcome: str) -> None:
        result = {**row["result"], **self.actual(row)}
        # a replaced prediction's work was cut short: a difference would read as "well under" when it was wasted
        diff, pct = (None, None) if outcome == "replaced" else rules.difference(row["prediction"]["tokens"], result["tokens"])
        self._store.update(row["id"], outcome=outcome, result=result, difference=diff, difference_pct=pct,
                           closed_at=int(self._clock()))

    def finalize(self) -> list[tuple[str, str]]:
        """Grade every open prediction whose ticket has ended, and reopen one whose pull request was reopened.
        Returns [(key, outcome)]. Reads the board only."""
        done = []
        for row in self._store.open_rows():
            key = row["ticket_key"]
            ticket = self._commands.get(key)
            ended = self._commands.last_note(key, review.ENDED)
            if ended in ("merged", "closed"):
                outcome = ended
            elif ticket is not None and str(ticket.stage) == "done":
                outcome = "abandoned"  # finished somewhere else, with no merge of ours
            else:
                continue
            self._close(row, outcome)
            done.append((key, outcome))
        for row in self._store.with_outcome("closed"):
            if (self._commands.last_note(row["ticket_key"], review.ENDED) == "open"
                    and self._store.latest(row["ticket_key"])["id"] == row["id"]):
                self._store.update(row["id"], outcome="", difference=None, difference_pct=None, closed_at=None)
        return done

    # --- why -----------------------------------------------------------------------------------

    def awaiting_explanation(self) -> list[str]:
        if not self.enabled:
            return []
        out = []
        for row in self._store.with_outcome("merged", "closed"):
            tried = str(row["id"]) in self._commands.notes(row["ticket_key"], EXPLAIN_TRIED)
            if not row["result"].get("explanation") and not tried:
                out.append(row["ticket_key"])
        return out

    def note_explaining(self, key: str) -> None:
        row = self._store.latest(key)
        if row:
            self._commands.record_note(key, "harness", EXPLAIN_TRIED, str(row["id"]))

    def explain(self, key: str, text: str) -> dict:
        row = self._store.latest(key)
        if row is None or row["outcome"] in ("", "replaced"):
            raise PredictionError("there is no finished prediction on this ticket to explain")
        if not text.strip():
            raise PredictionError("the explanation is empty")
        self._store.update(row["id"], result={**row["result"], "explanation": text.strip()[:rules.MAX_TEXT]})
        return {"saved": True}
