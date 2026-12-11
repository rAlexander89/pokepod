"""PokeRun: try each ticket that passed QA together with the others, before any of them is dispatched.

The run happens on a local branch (still named pp-dev) that is never pushed. It is rebuilt from main every time, so it holds
nothing but main and the tickets being tried. When two tickets collide, or a command fails on the combination, the person is
told; nothing is fixed for them, because fixing one ticket on top of another would put the other's commits in its pull request.

Every run follows a plan (`domain/delivery/pokerun.py`), written on the ticket. With approval off, the plan is built from the
configured test command alone and runs as soon as it may. With approval on, a person may edit it, and nothing runs until
they approve it; the run then uses exactly the commits and commands they approved.
"""

from __future__ import annotations

import json
from typing import Callable

from pokepod.domain.board import flag_card
from pokepod.application.delivery import repos
from pokepod.application.board.tickets import TicketCommands
from pokepod.application.ports.board import BoardQueries
from pokepod.application.ports.delivery import BrowserRunner, TestRunner, Workspace
from pokepod.application.ports.notifications import NoticeSink
from pokepod.domain.board.errors import BoardError
from pokepod.domain.delivery import pokerun
from pokepod.domain.delivery.roles import missing_approvals
from pokepod.domain.execution import browser_report
from pokepod.domain.execution.command_policy import entries_from_text
from pokepod.domain.shared import browser as browser_rules

HARNESS = "harness"
NOTE = "ppdev"  # the ticket history note that says which commit passed its PokeRun (stored name, kept)
SOURCE = "PokeRun"  # what a notice says it came from
KEPT_OUTPUT = 2000  # characters of each command's output kept on the ticket


class PokeRunBlocked(BoardError):
    pass


def passed_note(head: str) -> str:
    return f"ok:{head}"


def _read(note: str | None) -> dict | None:
    try:
        return json.loads(note) if note else None
    except ValueError:
        return None


class IntegrationService:
    def __init__(self, *, commands: TicketCommands, queries: BoardQueries, workspace: Workspace, tests: TestRunner,
                 notices: NoticeSink, approval: bool = False, clock=lambda: 0, browser: BrowserRunner | None = None, install_cmd: str = "",
                 build_cmd: tuple = (), repo_commands: Callable[[str], dict | None] = lambda key: None):
        self._repo_commands = repo_commands  # for a ticket outside the default repo: its own test, install and build
        self._build_cmd = tuple(build_cmd)
        self._install_cmd = install_cmd
        self._commands = commands
        self._queries = queries
        self._workspace = workspace
        self._tests = tests
        self._notices = notices
        self._approval = approval
        self._now = clock
        self._browser = browser  # None when the project has no app command: no browser check can be in a plan

    # --- which tickets ------------------------------------------------------------------------

    def _split(self) -> tuple[list[str], list[str]]:
        """(waiting to be tried, already passed at their current commit), among the QA-approved tickets."""
        waiting, passed = [], []
        for row in self._queries.keys_in_stages(("qa_approved", "ready_to_dispatch", "dispatched")):
            key = row["key"]
            head = self._workspace.branch_head(key)
            if head is None:
                continue
            if row["stage"] != "qa_approved":
                passed.append(key)
            elif not self._commands.get(key).flags:  # a flag means it is waiting for the person
                waiting.append(key)
        return waiting, passed

    def pending(self) -> list[str]:
        return self._split()[0]

    def runnable(self, test_cmd: str) -> list[str]:
        """The waiting tickets a run may start for now: with approval on, only those whose plan is approved."""
        waiting = self.pending()
        return waiting if not self._approval else [k for k in waiting if self.review(k, test_cmd) == "approved"]

    # --- the plan -----------------------------------------------------------------------------

    def plan(self, key: str, test_cmd: str) -> dict | None:
        """The plan as it would run now, or None when the ticket has no branch."""
        head = self._workspace.branch_head(key)
        if head is None:
            return None
        passed = [(k, self._workspace.branch_head(k)) for k in self._split()[1] if k != key and self._together(key, k)]
        ref, commit = repos.of(self._workspace, key).base_commit()
        test_cmd, install_cmd, build_cmd = self._commands_of(key, test_cmd)
        return pokerun.build(head=head, base={"ref": ref, "commit": commit}, passed=passed, test_cmd=test_cmd,
                             install_cmd=install_cmd, build_cmd=build_cmd, edit=self._edit(key) if self._approval else None, **self._browsing(key))

    def _together(self, key: str, other: str) -> bool:
        """Only tickets of one repo can be tried together."""
        found = self._workspace.repos if isinstance(self._workspace, repos.RoutedWorkspace) else None
        return found is None or found.name(key) == found.name(other)

    def _commands_of(self, key: str, test_cmd: str) -> tuple[str, str, tuple]:
        own = self._repo_commands(key)
        if own is None:
            return test_cmd, self._install_cmd, self._build_cmd
        return own["test_cmd"], own["install_cmd"], tuple(own["build_cmd"])

    def _browsing(self, key: str) -> dict:
        """What a plan's browser check starts from: only with approval on, so a person sees the pages before they run."""
        if not self._approval or self._browser is None or self._repo_commands(key) is not None:
            return {}
        notes = [n for e in self._commands.history(key) if e.kind == browser_rules.NOTE and e.actor == "qa"
                 and (n := browser_report.read_note(e.detail))]
        found = None
        if notes:
            try:
                found = browser_rules.targets(notes[-1].get("targets"))
            except browser_rules.BadTarget:
                found = None
        return {"browser_targets": found, "can_browse": True}

    def _edit(self, key: str) -> dict | None:
        """What a person last changed. With approval off it is never read: only the configured command runs then."""
        stored = _read(self._commands.last_note(key, pokerun.PLAN_NOTE))
        return stored if stored and stored.get("edited") else None

    def approved_plan(self, key: str) -> dict | None:
        """The approval in force: given since the ticket last arrived at QA approved, and not yet used by a run."""
        found = None
        for e in self._commands.history(key):
            if (e.kind == "stage" and e.to_value == "qa_approved") or e.kind == pokerun.RESULT_NOTE:
                found = None
            elif e.kind == pokerun.APPROVED_NOTE:
                found = _read(e.detail)
        return found

    def review(self, key: str, test_cmd: str) -> str:
        """"needed", "stale" or "approved" for a ticket with a branch; "" when there is nothing to approve."""
        if not self._approval:
            return ""
        now = self.plan(key, test_cmd)
        if now is None:
            return ""
        approved = self.approved_plan(key)
        return pokerun.state(approved and approved["plan"], now)

    def write_plan(self, key: str, test_cmd: str, *, notify: bool = True) -> None:
        """Keep the ticket's plan note up to date. Nothing is added when nothing changed."""
        plan = self.plan(key, test_cmd)
        if plan is None:
            return
        detail = json.dumps(plan, sort_keys=True)
        if self._commands.last_note(key, pokerun.PLAN_NOTE) == detail:
            return
        self._commands.record_note(key, HARNESS, pokerun.PLAN_NOTE, detail)
        if notify and self._approval and self.review(key, test_cmd) != "approved":
            self._notices.raise_notice("info", SOURCE, f"{key}: the PokeRun plan is ready for you to approve",
                                       ticket=key, stage="qa_approved")

    def write_plans(self, test_cmd: str) -> None:
        for key in self.pending():
            self.write_plan(key, test_cmd)

    # --- what a person does -------------------------------------------------------------------

    def _in_review(self, key: str, test_cmd: str) -> dict:
        ticket = self._commands.get(key)
        if ticket is None:
            raise PokeRunBlocked(f"no ticket {key}")
        if ticket.stage != "qa_approved":
            raise PokeRunBlocked(f"{key} is not waiting for a PokeRun")
        plan = self.plan(key, test_cmd)
        if plan is None:
            raise PokeRunBlocked(f"{key} has no branch to run")
        return plan

    def edit(self, key: str, test_cmd: str, *, text: str, left_out: list[str], timeout: str = "", by: str = "user",
             browser: str | None = None) -> None:
        """Change what will run: one command a line (`[network]` in front of one that needs it), tickets left out, the
        time limit, and the browser check's targets, one a line (empty removes it, None keeps it). A command the policy
        refuses, or a target that is not a page and known steps, saves nothing. Only a person's request comes here."""
        if not self._approval:
            raise PokeRunBlocked("the plan can be edited when PokeRun approval is on (Settings): with it off, only the "
                                 "configured test command runs")
        plan = self._in_review(key, test_cmd)
        test_cmd, install_cmd, build_cmd = self._commands_of(key, test_cmd)
        entries = entries_from_text(text)
        seen = pokerun.browser_of(plan)
        if browser is not None:
            try:
                wanted = browser_rules.parse_lines(browser)
            except browser_rules.BadTarget as e:
                raise PokeRunBlocked(f"not saved, the browser check: {e}") from None
            if wanted and self._browser is None:
                raise PokeRunBlocked("not saved: a browser check needs the app command (agents.app_cmd)")
            source = seen["source"] if seen and seen["targets"] == wanted else pokerun.YOURS
            seen = pokerun.browser_check(wanted, source=source) if wanted else None
        if not entries and not seen:
            raise PokeRunBlocked("the plan needs at least one command")
        if len(entries) > pokerun.MAX_COMMANDS:
            raise PokeRunBlocked(f"a plan may have at most {pokerun.MAX_COMMANDS} commands")
        try:
            seconds = int(timeout or pokerun.TIMEOUT)
        except ValueError:
            raise PokeRunBlocked("the time limit is a number of seconds") from None
        if not 1 <= seconds <= pokerun.MAX_TIMEOUT:
            raise PokeRunBlocked(f"the time limit is between 1 and {pokerun.MAX_TIMEOUT} seconds")
        checks = [pokerun.command_check(e["pattern"], test_cmd=test_cmd, install_cmd=install_cmd, build_cmd=build_cmd, network=e["network"], timeout=seconds)
                  for e in entries]
        for check in checks:
            if check["source"] == pokerun.CONFIGURED:
                continue
            why = self._tests.refusal(check["command"], check["network"])
            if why:
                raise PokeRunBlocked(f"not saved, {check['command']!r} cannot be in a plan: {why}")
        passed = [(x["key"], x["commit"]) for x in plan["layered"]]
        passed += [(k, "") for k in plan["left_out"] if k in set(left_out)]
        edited = pokerun.build(head=plan["head"], base=plan["base"], passed=passed, test_cmd=test_cmd,
                               install_cmd=install_cmd, build_cmd=build_cmd,
                               edit={"checks": checks + ([seen] if seen else []), "left_out": left_out},
                               **self._browsing(key))
        self._commands.record_note(key, by, pokerun.PLAN_NOTE, json.dumps(edited, sort_keys=True))

    def approve(self, key: str, test_cmd: str, *, seen: str, confirm: bool, by: str = "user") -> None:
        """Approve the plan the person was looking at (`seen` is its fingerprint)."""
        if not self._approval:
            raise PokeRunBlocked("PokeRun approval is off: there is nothing to approve")
        plan = self._in_review(key, test_cmd)
        if not confirm:
            raise PokeRunBlocked("approving the PokeRun needs an explicit confirm")
        if self._commands.get(key).flags:
            raise PokeRunBlocked(f"{key} is flagged: answer the flag first")
        if not plan["checks"]:
            raise PokeRunBlocked("the plan has no command: add one with Edit plan")
        if seen != pokerun.fingerprint(plan):
            raise PokeRunBlocked("not approved: the plan changed while you were reading it. Read it again.")
        self.write_plan(key, test_cmd, notify=False)  # they are reading it: no "ready for you" notice
        self._commands.record_note(key, by, pokerun.APPROVED_NOTE,
                                   json.dumps({"by": by, "at": int(self._now()), "plan": plan}, sort_keys=True))

    def send_back(self, key: str, reason: str, *, by: str = "user") -> None:
        ticket = self._commands.get(key)
        if ticket is None or ticket.stage != "qa_approved":
            raise PokeRunBlocked(f"{key} is not waiting for a PokeRun")
        if not reason.strip():
            raise PokeRunBlocked("say why: QA reads it on its next run")
        self._commands.add_comment(key, by, f"PokeRun plan sent back to QA: {reason.strip()}", origin="user")
        for flag in list(ticket.flags):
            self._commands.clear_flag(key, flag, by)
        self._commands.move_stage(key, "ready_for_qa", by, f"sent back from the PokeRun: {reason.strip()[:120]}")

    def result(self, key: str) -> dict | None:
        """The last run: what ran, against which plan, and how each command ended."""
        return _read(self._commands.last_note(key, pokerun.RESULT_NOTE))

    # --- the run ------------------------------------------------------------------------------

    def try_ticket(self, key: str, test_cmd: str) -> bool:
        """Run the ticket's PokeRun. True when it passes. With approval on and none in force, nothing happens."""
        head = self._workspace.branch_head(key)
        missing = missing_approvals(self._commands.approvals_at(key, head))
        if missing:
            return self._tell(key, f"PokeRun not run: {key} at {head[:8]} is missing approval from {', '.join(sorted(missing))}.")
        if self._approval:
            if self.review(key, test_cmd) != "approved":
                return False
            plan = self.approved_plan(key)["plan"]
        else:
            self.write_plan(key, test_cmd)
            plan = self.plan(key, test_cmd)
        if not plan["checks"]:
            return self._tell(key, f"{key} has no PokeRun: no test command is configured.")
        others = [x["key"] for x in plan["layered"]]
        commits = {x["key"]: x["commit"] for x in plan["layered"]} | {key: plan["head"]}
        try:
            built = self._workspace.build_pp_dev(key, others, at=commits, base=plan["base"]["commit"])
        except RuntimeError as e:
            return self._finish(key, plan, [], f"PokeRun failed: could not merge {key} for the run: {e}")
        skipped = [k for k in others if k not in built.included]
        if built.files:
            other = ", ".join(built.collides_with) or "main"
            return self._finish(key, plan, [], f"PokeRun failed: {key} collides with {other} in {', '.join(built.files)}.",
                                skipped)
        under = ", ".join(built.included) or "main alone"
        runs, message = [], ""
        for check in plan["checks"]:
            if check["kind"] == "browser":
                ran, name = self._browse(key, check, plan), "browser check"
            else:
                ran, name = self._tests.run(check), check["command"]
            runs.append({"command": name, "exit_code": ran["exit_code"], "timed_out": ran["timed_out"],
                         "duration_s": ran["duration_s"], "output": ran["output"][-KEPT_OUTPUT:],
                         **({"skipped": True} if ran.get("skipped") else {})})
            if ran["exit_code"] != 0:
                how = "ran past its time limit" if ran["timed_out"] else f"exited {ran['exit_code']}"
                if check["kind"] == "browser":
                    how = "failed"
                message = f"PokeRun failed: `{name}` {how} with {key} on top of {under}: {ran['output'][-500:]}"
                break
        return self._finish(key, plan, runs, message, skipped)

    def _browse(self, key: str, check: dict, plan: dict) -> dict:
        """Run the plan's browser check on the merged checkout. It fails on errors main does not show. With no browser on
        this machine it is skipped, and says how to install one."""
        started = self._now()
        if self._browser is None:
            return {"exit_code": 0, "timed_out": False, "duration_s": 0.0, "skipped": True,
                    "output": "skipped: no app command is configured (agents.app_cmd)"}
        try:
            report, run_id = self._browser.run(key, check["targets"], ("main", plan["base"]["commit"]))
        except Exception as e:
            return {"exit_code": 1, "timed_out": False, "duration_s": float(self._now() - started), "output": str(e)}
        self._commands.record_note(key, HARNESS, browser_rules.NOTE, browser_report.note(report, run_id))
        counted = browser_report.counts(report)
        failed = report["status"] == "failed" or counted["new"] > 0
        return {"exit_code": 1 if failed else 0, "timed_out": False, "duration_s": float(self._now() - started),
                "output": report["summary"], "skipped": report["status"] == "unavailable"}

    def _finish(self, key: str, plan: dict, runs: list, message: str, skipped: list | None = None) -> bool:
        ok = not message
        self._commands.record_note(key, HARNESS, pokerun.RESULT_NOTE, json.dumps(
            {"ok": ok, "at": int(self._now()), "plan": plan, "runs": runs, "message": message, "skipped": skipped or []},
            sort_keys=True))
        if not ok:
            return self._tell(key, message)
        self._commands.record_note(key, HARNESS, NOTE, passed_note(plan["head"]), once=True)
        self._commands.move_stage(key, "ready_to_dispatch", HARNESS, f"passed its PokeRun at {plan['head'][:8]}")
        return True

    def _tell(self, key: str, message: str) -> bool:
        card = flag_card.of("stuck", message, "Re-run the PokeRun, or send the ticket back to Dev saying what to change.")
        self._commands.set_flag(key, "needs-human", HARNESS, message, announce=False, card=card)
        self._commands.add_comment(key, HARNESS, message)
        self._notices.raise_notice("warning", SOURCE, flag_card.headline(card), ticket=key, stage="qa_approved")
        return False
