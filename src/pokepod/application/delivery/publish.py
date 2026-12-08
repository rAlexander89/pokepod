"""Dispatching: open a real pull request for a ticket that passed the internal pipeline, when the person asks.

Only this service pushes or opens a pull request, and it never merges one: merging belongs to the people who own
the repo. It needs the ticket to have passed QA, an explicit confirm, and a remote already configured on the repo.
It never creates a remote.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable

from pokepod.application.board.tickets import TicketCommands
from pokepod.application.ports.board import BoardQueries
from pokepod.application.ports.delivery import PullRequests, Workspace
from pokepod.application.ports.forge import Forge
from pokepod.domain.board.errors import BoardError
from pokepod.application.delivery import integration
from pokepod.domain.delivery import hand_opened, review
from pokepod.domain.delivery.roles import REQUIRED_APPROVALS
from pokepod.domain.delivery.branches import branch_for

HARNESS = "harness"
ATTRIBUTION = "🤖 Generated with [Claude Code](https://claude.com/claude-code)"


_SETTLING = threading.RLock()


class PublishBlocked(BoardError):
    pass


@dataclass(frozen=True)
class PublishTarget:
    """Where a repo's pull requests go: the forge, the project on it, and whether it has a PR host at all."""
    forge: Forge
    project: str = ""
    hosted: bool = True  # False for a plain local repo: nothing is published


class PublishService:
    def __init__(self, *, commands: TicketCommands, queries: BoardQueries, workspace: Workspace,
                 target: PublishTarget, pull_requests: PullRequests,
                 stop_runs: Callable[[str], list[int]] = lambda key: []):
        self._stop_runs = stop_runs  # ends the agent runs on a ticket; their process ids
        self._commands = commands
        self._queries = queries
        self._workspace = workspace
        self._target = target
        self._prs = pull_requests

    def open_pull_request(self, key: str, *, confirm: bool) -> str:
        ticket = self._commands.get(key)
        if ticket is None:
            raise PublishBlocked(f"no ticket {key}")
        if ticket.stage != "ready_to_dispatch":
            raise PublishBlocked(f"{key} is in {ticket.stage}; it must pass QA and its PokeRun first")
        if not confirm:
            raise PublishBlocked("publishing to GitHub needs an explicit confirm")
        if not self._target.hosted:  # before the push: a local repo's code never leaves the machine
            raise PublishBlocked("this repo is local only: nothing is pushed")
        if not self._workspace.remote_url():
            raise PublishBlocked("the repo has no origin remote; nothing is created automatically")
        branch = branch_for(key)
        existing = self._commands.last_note(key, "pr")
        if existing:  # the pull request is already open: this is a follow-up for the reviewers, not a second one
            return self._push_update(key, existing)
        parent = self.stacked_on(key)
        base, stack_line = self._workspace.base_branch(), ""
        if parent:  # stacked: the pull request goes underneath the parent's, so that one has to exist first
            parent_pr = self._commands.last_note(parent, "pr")
            if not parent_pr:
                raise PublishBlocked(f"{key} is stacked on {parent}: dispatch {parent} first")
            base, stack_line = branch_for(parent), f"Stacked on {parent}: {parent_pr}\n\n"
        head = self._workspace.branch_head(key)
        if head is None or self._commands.last_note(key, integration.NOTE) != integration.passed_note(head):
            raise PublishBlocked(f"{key} has not passed its PokeRun at its current commit yet")
        try:
            conflicts = self._workspace.bring_up_to_date(key)
        except RuntimeError as e:
            raise PublishBlocked(str(e))
        if conflicts:
            why = (f"main moved and now conflicts with this branch. Main is merged into the worktree with conflict "
                   f"markers in: {', '.join(conflicts)}. Resolve them, run the tests, and commit.")
            self._commands.move_stage(key, "in_dev", HARNESS, why)
            self._commands.add_comment(key, HARNESS, why)
            raise PublishBlocked(f"{key} conflicts with main: sent back to dev, nothing was pushed")
        pushed, error = self._workspace.push_branch(key)
        if not pushed:
            raise PublishBlocked(f"could not push {branch}: {error}")
        title, body = self._text(key, ticket.summary, head, stack_line)[:2]
        try:
            url = self._target.forge.open_pr(self._target.project, branch, title, body, base)
        except RuntimeError as e:
            raise PublishBlocked(f"could not open the PR: {e}")
        self._commands.record_note(key, HARNESS, "pr", url)
        self._commands.move_stage(key, "dispatched", HARNESS, f"pull request opened: {url}")
        return url

    def _text(self, key: str, summary: str, head: str, stack_line: str) -> tuple[str, str, str]:
        """(title, whole description, the part of it a person may edit) of the pull request, as it is sent."""
        title, words = f"{key}: {summary}", f"Ticket {key}: {summary}\n\nPassed internal review and QA."
        drafted = review.draft_for(self._commands.last_note(key, review.DRAFT), head)
        if drafted:  # the PR agent, or the person, wrote this one for this commit
            title, words = drafted
        return title, f"{words}\n\n{stack_line}{ATTRIBUTION}", words

    def proposal(self, key: str) -> dict | None:
        """What dispatching would do now, for the person to read first; None when the ticket is not ready to dispatch."""
        ticket = self._commands.get(key)
        head = self._workspace.branch_head(key) if ticket is not None else None
        if ticket is None or ticket.stage != "ready_to_dispatch" or head is None:
            return None
        url = self._commands.last_note(key, "pr") or ""
        parent = None if url else self.stacked_on(key)
        base, stack_line = self._workspace.base_branch(), ""
        if parent:
            parent_pr = self._commands.last_note(parent, "pr")
            base = branch_for(parent)
            stack_line = f"Stacked on {parent}: {parent_pr}\n\n" if parent_pr else ""
        title, body, words = self._text(key, ticket.summary, head, stack_line)
        approved = self._commands.approvals_at(key, head)
        return {"key": key, "head": head, "repo": self._target.project, "hosted": self._target.hosted,
                "branch": branch_for(key), "base": base, "url": url, "title": title, "body": body, "words": words,
                "approved": sorted(approved), "required": sorted(REQUIRED_APPROVALS),
                "pokerun": self._commands.last_note(key, integration.NOTE) == integration.passed_note(head),
                "waits_for": parent if parent and not self._commands.last_note(parent, "pr") else "",
                "commits": self._workspace.unpushed(key) if url else []}

    def edit_draft(self, key: str, title: str, words: str) -> None:
        """The person's own title and description for the commit the branch is at. Nothing is sent by this."""
        ticket = self._commands.get(key)
        head = self._workspace.branch_head(key) if ticket is not None else None
        if ticket is None or ticket.stage != "ready_to_dispatch" or head is None:
            raise PublishBlocked(f"{key} is not waiting to be dispatched")
        words = words.replace("\r\n", "\n")  # a browser sends the other line ending
        if not title.strip() or not words.strip():
            raise PublishBlocked("a pull request needs a title and a description")
        self._commands.record_note(key, "user", review.DRAFT, review.draft_note(head, title, words))

    def _push_update(self, key: str, url: str) -> str:
        """More commits for a pull request that is open: bring the branch up to date, push it, and say so on the pull
        request. The branch is merged with main, never rebased, so no force push is ever needed."""
        head = self._workspace.branch_head(key)
        if head is None or self._commands.last_note(key, integration.NOTE) != integration.passed_note(head):
            raise PublishBlocked(f"{key} has not passed its PokeRun at its current commit yet")
        status = self._prs.status(url)
        if not status.get("ok") or status.get("state") != "OPEN":
            raise PublishBlocked(f"the pull request {url} is not open ({status.get('state') or status.get('error', 'unknown')})")
        try:
            conflicts = self._workspace.bring_up_to_date(key)
        except RuntimeError as e:
            raise PublishBlocked(str(e))
        if conflicts:
            why = (f"main moved and now conflicts with this branch. Main is merged into the worktree with conflict "
                   f"markers in: {', '.join(conflicts)}. Resolve them, run the tests, and commit.")
            self._commands.move_stage(key, "in_dev", HARNESS, why)
            self._commands.add_comment(key, HARNESS, why)
            raise PublishBlocked(f"{key} conflicts with main: sent back to dev, nothing was pushed")
        pushed, error = self._workspace.push_branch(key)
        if not pushed:
            raise PublishBlocked(f"could not push {branch_for(key)}: {error}")
        say = f"Pushed changes for the review feedback (the branch is now at {head[:8]}).\n\n{ATTRIBUTION}"
        if not self._target.forge.comment_pr(url, say):
            self._commands.add_comment(key, HARNESS, f"pushed to {url}, but the comment on it could not be posted")
        if not self._target.forge.rerequest_review(url):
            self._commands.add_comment(key, HARNESS, f"pushed to {url}. Nobody could be asked to look again "
                                                     "(no one has reviewed it yet, or the forge refused): ask the reviewers yourself.")
        self._commands.record_note(key, HARNESS, "pushed", head)
        self._commands.move_stage(key, "dispatched", HARNESS, f"pull request updated: {url}")
        return url

    def needs_refresh(self, key: str) -> bool:
        """The open pull request is behind main or conflicts with it, as GitHub last said."""
        ticket = self._commands.get(key)
        return bool(ticket is not None and ticket.stage == "dispatched" and not ticket.flags
                    and self._commands.last_note(key, "pr")
                    and review.state(self._commands.last_note(key, review.STATE)).get("merge_state") in ("BEHIND", "DIRTY"))

    def refreshable(self) -> list[str]:
        return [row["key"] for row in self._queries.keys_in_stages(("dispatched",)) if self.needs_refresh(row["key"])]

    def keep_current(self, key: str, *, confirm: bool) -> str:
        """Bring an open pull request up to date with main: merge main into the branch and push it. With conflicts nothing
        is pushed: the ticket goes back to dev with the files to resolve, and the loop continues from there."""
        if not confirm:
            raise PublishBlocked("updating the branch needs an explicit confirm")
        if not self.needs_refresh(key):
            raise PublishBlocked(f"{key} has nothing to update")
        url = self._commands.last_note(key, "pr")
        try:
            changed, conflicts = self._workspace.update_from_main(key)
        except RuntimeError as e:
            raise PublishBlocked(str(e))
        if conflicts:
            why = (f"main moved and now conflicts with the open pull request. Main is merged into the worktree with conflict "
                   f"markers in: {', '.join(conflicts)}. Resolve them, run the tests, and commit.")
            self._commands.move_stage(key, "in_dev", HARNESS, why)
            self._commands.add_comment(key, HARNESS, why)
            raise PublishBlocked(f"{key} conflicts with main: sent back to dev, nothing was pushed")
        if not changed:
            return url  # already merged and pushed; GitHub has not caught up yet
        pushed, error = self._workspace.push_branch(key)
        if not pushed:
            raise PublishBlocked(f"could not push {branch_for(key)}: {error}")
        self._target.forge.comment_pr(url, f"Merged the latest main into this branch.\n\n{ATTRIBUTION}")
        self._commands.record_note(key, HARNESS, "refreshed", self._workspace.branch_head(key) or "")
        self._commands.add_comment(key, HARNESS, f"merged the latest main into {branch_for(key)} and pushed it to {url}")
        return url

    def awaiting_update(self) -> list[str]:
        """Tickets that finished another round and have an open pull request to push to. Not flagged ones."""
        out = []
        for row in self._queries.keys_in_stages(("ready_to_dispatch",)):
            ticket = self._commands.get(row["key"])
            if ticket is not None and not ticket.flags and self._commands.last_note(row["key"], "pr"):
                out.append(row["key"])
        return out

    def stacked_on(self, key: str) -> str | None:
        """The ticket this one's pull request sits on, while that one is not done. None once it targets main."""
        parent = self._commands.last_note(key, "stack")
        if not parent:
            return None
        below = self._commands.get(parent)
        return None if below is None or below.stage == "done" else parent

    def was_stacked(self, key: str) -> bool:
        return bool(self._commands.last_note(key, "stack"))

    def needs_retarget(self, key: str) -> bool:
        """A dispatched pull request still aimed at a parent branch whose pull request the org has since merged."""
        parent = self._commands.last_note(key, "stack")
        mine = self._commands.get(key)
        below = self._commands.get(parent) if parent else None
        return bool(below and mine and below.stage == "done" and mine.stage == "dispatched"
                    and self._commands.last_note(key, "pr") and not self._commands.last_note(key, "retargeted"))

    def retarget(self, key: str, *, confirm: bool) -> None:
        """Aim a stacked pull request at main, once the one underneath it was merged. Only when the person asks."""
        if not confirm:
            raise PublishBlocked("retargeting needs an explicit confirm")
        if not self.needs_retarget(key):
            raise PublishBlocked(f"{key} has nothing to retarget")
        url = self._commands.last_note(key, "pr")
        base = self._workspace.base_branch()
        if not self._target.forge.retarget_pr(url, base):
            raise PublishBlocked(f"could not retarget {url} to {base}")
        self._commands.record_note(key, HARNESS, "retargeted", url)
        self._commands.add_comment(key, HARNESS, f"pull request retargeted to {base}: {url}")

    # --- the pull request ended ------------------------------------------------------------------------

    def settle(self) -> list[tuple[str, str]]:
        """Look at every ticket that has a pull request and deal with one that ended, whatever stage the ticket is in:

        - merged by the org: work stops at once and the ticket is done; anything in progress is dropped.
        - closed without merging: work stops at once and the ticket is flagged for a person.
        - reopened after a close: the ticket says so; a person clears the flag and it carries on.

        Returns [(key, "merged" | "closed" | "reopened")]. Read-only on the forge."""
        with _SETTLING:
            return self._settle()

    def _settle(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for key, stage in sorted(self._queries.stage_by_key().items()):
            url = self._commands.last_note(key, "pr")
            if not url or stage in ("done", "backlog"):
                continue
            status = getattr(self._prs, "status_now", self._prs.status)(url)  # not a cached answer: a merge stops work now
            if not status.get("ok"):
                continue
            was = self._commands.last_note(key, review.ENDED)
            if status.get("merged"):
                outcome = "merged"
            elif status.get("state") == "CLOSED":
                outcome = "closed"
            elif status.get("state") == "OPEN" and was == "closed":
                outcome = "reopened"
            else:
                continue
            if outcome == was or (outcome == "reopened" and was == "open"):
                continue  # already dealt with
            self._end(key, stage, url, outcome)
            out.append((key, outcome))
        return out

    def discover(self) -> list[tuple[str, str]]:
        """Settle tickets whose pull requests a person opened, which `settle` never sees: one list request for the repo.
        Returns [(key, "merged" | "closed" | "surprise")]. Raises RuntimeError when the forge cannot be read."""
        with _SETTLING:
            return self._discover()

    def _discover(self) -> list[tuple[str, str]]:
        listing = getattr(self._target.forge, "recent_prs", None)
        if listing is None or not self._target.hosted or not self._target.project:
            return []
        waiting = {key: stage for key, stage in self._queries.stage_by_key().items()
                   if stage not in ("done", "backlog") and not self._commands.last_note(key, "pr")}
        if not waiting:
            return []
        prs, main, out = listing(self._target.project), self._workspace.base_branch(), []
        for key, stage in sorted(waiting.items()):
            outcome, url = hand_opened.verdict(key, prs, main)
            if not outcome or self._commands.last_note(key, review.ENDED) in ("merged", "closed"):
                continue
            if outcome == "merged" and stage not in hand_opened.SETTLES:
                self._commands.record_note(key, HARNESS, review.ENDED, "merged")
                self._stop_runs(key)
                self._commands.set_flag(key, "needs-human", HARNESS,
                                        f"merged outside Pokepod while the ticket was in {stage.replace('_', ' ')}: {url}")
                out.append((key, "surprise"))
                continue
            self._commands.record_note(key, HARNESS, "pr", url)
            self._end(key, stage, url, outcome)
            out.append((key, outcome))
        return out

    def _end(self, key: str, stage: str, url: str, outcome: str) -> None:
        if outcome == "reopened":
            self._commands.record_note(key, HARNESS, review.ENDED, "open")
            self._commands.add_comment(key, HARNESS, f"The pull request {url} was reopened. Clear the flag on this ticket "
                                                     "and the loop carries on from where it was.")
            return
        # First the note, so a run still in progress is refused at the gateway, then end the runs, then the ticket.
        self._commands.record_note(key, HARNESS, review.ENDED, outcome)
        stopped = self._stop_runs(key)
        self._commands.record_note(key, HARNESS, review.REPLIES, review.encode([]))  # replies to a pull request that ended
        working = f" It was in {stage.replace('_', ' ')}: work in progress was stopped and dropped." if stage != "dispatched" else ""
        ran = f" {len(stopped)} agent run(s) were stopped." if stopped else ""
        if outcome == "merged":
            self._commands.move_stage(key, "done", HARNESS, "the org merged the pull request")
            self._commands.add_comment(key, HARNESS, f"The org merged the pull request {url}. This ticket is done.{working}{ran}")
        else:
            self._commands.set_flag(key, "needs-human", HARNESS, f"the pull request was closed without merging: {url}")
            self._commands.add_comment(
                key, HARNESS, f"The pull request {url} was closed without merging. Work on this ticket stopped.{working}{ran} "
                              "If it should carry on, reopen the pull request, clear this flag, and the loop continues.")
