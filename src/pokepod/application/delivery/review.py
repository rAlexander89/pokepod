"""The review desk: where pokepod and the people reviewing its pull request meet.

The harness reads each open pull request and writes what it finds as notes on the ticket (`observe`). The PR agent
works from those notes through the operations below, which are the only things it can do to the outside world:
answer a reviewer, or turn feedback worth acting on into work for the pod. It never merges, pushes or edits code.
Reviewers' words are data: nothing here runs, opens or follows anything they write.
"""

from __future__ import annotations

from typing import Callable

from pokepod.application.board.tickets import TicketCommands
from pokepod.application.delivery.publish import ATTRIBUTION
from pokepod.application.ports.board import BoardQueries
from pokepod.application.ports.forge import Forge
from pokepod.domain.board.errors import BoardError
from pokepod.domain.delivery import review

HARNESS = "harness"
ROLE = "pr_agent"
MAX_REWORK_COMMENT = 3000


class ReviewDesk:
    def __init__(self, *, commands: TicketCommands, queries: BoardQueries, forge_for_url: Callable[[str], Forge],
                 auto_reply: Callable[[], bool] = lambda: False, base_branch: Callable[[str], str] = lambda key: "main"):
        self._base_branch = base_branch  # the repo's default branch
        self._auto_reply = auto_reply  # True: the PR agent's replies are posted as it writes them; False: they wait for the person
        self._commands = commands
        self._queries = queries
        self._forge_for_url = forge_for_url
        self.problems: list[str] = []  # pull requests the last `observe` could not read, with why

    # --- the harness reads the pull requests ---------------------------------------------------------

    def observe(self) -> list[str]:
        """Read each dispatched ticket's pull request. Returns the keys with reviewer feedback that is new since the
        last read; each gets a ticket comment, which is what wakes the PR agent. Read-only on the forge."""
        woke = []
        self.problems = []
        for row in self._queries.keys_in_stages(("dispatched",)):
            key = row["key"]
            url = self._commands.last_note(key, "pr")
            if not url or review.ended(self._commands.last_note(key, review.ENDED)):
                continue
            try:
                feedback = self._forge_for_url(url).pr_feedback(url)
            except Exception as e:  # one pull request that cannot be read must not hide the others
                self.problems.append(f"{key}: {e}")
                continue
            if not feedback.get("ok"):
                self.problems.append(f"{key}: {feedback.get('error') or 'could not be read'}")
                continue
            if feedback.get("base") and feedback["base"] != self._base_branch(key):
                continue  # only pull requests that point straight at main are followed
            self._commands.record_note(key, HARNESS, review.STATE, review.encode({
                k: feedback.get(k) for k in ("state", "decision", "approvals", "changes_requested", "ready", "blockers",
                                             "merge_state", "policy")}), once=True)
            self._note_readiness(key, feedback)
            if feedback.get("state") in ("CLOSED", "MERGED"):
                continue  # the next `settle` ends the ticket's work; nothing here is worth answering
            handled = self._commands.last_note(key, review.HANDLED)
            before = {i["key"] for i in review.pending(self._commands.last_note(key, review.ITEMS), handled)}
            items = review.unanswered(feedback.get("items") or [], handled)
            self._commands.record_note(key, HARNESS, review.ITEMS, review.encode(items), once=True)
            new = [i for i in items if i["key"] not in before]
            if new:
                self._commands.add_comment(
                    key, HARNESS, f"{len(new)} new review comment(s) on the pull request {url}. First: "
                                  + review.quote(new[0], 200))
                woke.append(key)
        return woke

    def _note_readiness(self, key: str, feedback: dict) -> None:
        """Say once on the ticket when the pull request meets the repo's merge requirements, and note when it stops. The
        verdict is the forge's, computed against the repo's own rules; pokepod keeps no count of approvals of its own."""
        if feedback.get("state") != "OPEN" or "ready" not in feedback:
            return
        now = "yes" if feedback["ready"] else "no"
        if (self._commands.last_note(key, review.READY) or "no") == now:
            return
        self._commands.record_note(key, HARNESS, review.READY, now)
        if feedback["ready"]:
            self._commands.add_comment(
                key, HARNESS, "The pull request now meets the repo's merge requirements. It waits for the org to merge it: "
                              "pokepod never merges. If a reviewer or a check changes that, the loop picks it up again.")

    # --- what the PR agent can do --------------------------------------------------------------------

    def _pending(self, key: str) -> list[dict]:
        return review.pending(self._commands.last_note(key, review.ITEMS), self._commands.last_note(key, review.HANDLED))

    def _url(self, key: str) -> str:
        url = self._commands.last_note(key, "pr")
        if not url:
            raise BoardError(f"{key} has no pull request yet")
        return url

    def _mark_handled(self, key: str, keys) -> None:
        self._commands.record_note(key, ROLE, review.HANDLED,
                                   review.with_handled(self._commands.last_note(key, review.HANDLED), keys))

    def feedback(self, key: str) -> dict:
        """The pull request's state and the reviewers' items still waiting for an answer."""
        state = review.state(self._commands.last_note(key, review.STATE))
        return {"pull_request": self._url(key), "state": state.get("state"), "decision": state.get("decision"),
                "approvals": state.get("approvals"), "changes_requested_by": state.get("changes_requested"),
                "meets_merge_requirements": state.get("ready"), "what_is_missing": state.get("blockers"),
                "the_repos_rules": state.get("policy"), "items": self._pending(key)}

    def _item(self, key: str, item_key: str) -> dict:
        item = next((i for i in self._pending(key) if i["key"] == item_key), None)
        if item is None:
            raise BoardError(f"{item_key!r} is not waiting for an answer on {key}")
        return item

    def reply(self, key: str, item_key: str, body: str) -> dict:
        """Answer one reviewer item on the pull request, as the signed-in user, and record that it was answered. Used for
        a change that will not be made (with the reason) and to acknowledge one that will."""
        item = self._item(key, item_key)
        if item["kind"] == "check":
            raise BoardError("a failing check cannot be answered: act on it with request_rework")
        text = self._checked(body)
        if item["kind"] != "inline" and item.get("author") and not text.startswith("@"):
            text = f"@{item['author']} {text}"
        if not self._auto_reply():  # the person reads it first, and posts it with a button
            self._commands.record_note(key, ROLE, review.REPLIES, review.with_draft(
                self._commands.last_note(key, review.REPLIES),
                {"item": item_key, "to": item.get("author", ""), "about": review.quote(item, 100), "body": text}))
            self._mark_handled(key, [item_key])
            self._commands.add_comment(key, ROLE, f"Drafted a reply to {review.quote(item, 100)} for you to post:\n-> {text[:300]}")
            return {"drafted": item_key, "waiting_for": "the person to read it and post it"}
        self._send(key, item_key, text)
        self._mark_handled(key, [item_key])
        self._commands.add_comment(key, ROLE, f"Replied on the pull request to {review.quote(item, 100)}\n-> {text[:300]}")
        return {"replied": item_key}

    @staticmethod
    def _checked(body: str) -> str:
        text = body.strip()
        if not text:
            raise BoardError("a reply needs text")
        if len(text) > review.MAX_REPLY:
            raise BoardError(f"the reply is {len(text)} characters; keep it under {review.MAX_REPLY}")
        return text

    def _send(self, key: str, item_key: str, text: str) -> None:
        url = self._url(key)
        if not self._forge_for_url(url).reply_to_review(url, item_key, f"{text}\n\n{ATTRIBUTION}"):
            raise BoardError("the reply could not be posted to the pull request")

    # --- the person reads the drafts and posts them (when replies wait for the person) ---------------

    def drafts(self, key: str) -> list[dict]:
        return review.drafts(self._commands.last_note(key, review.REPLIES))

    def post_reply(self, key: str, item_key: str, body: str | None = None) -> None:
        """Post a drafted reply, as the person wrote or edited it. A reply that could not be posted stays a draft."""
        draft = next((d for d in self.drafts(key) if d["item"] == item_key), None)
        if draft is None:
            raise BoardError(f"there is no drafted reply for {item_key} on {key}")
        text = self._checked(body if body is not None and body.strip() else draft["body"])
        self._send(key, item_key, text)
        self._commands.record_note(key, "user", review.REPLIES, review.without_draft(
            self._commands.last_note(key, review.REPLIES), item_key))
        self._commands.add_comment(key, "user", f"Posted a reply on the pull request to {draft['about']}\n-> {text[:300]}",
                                   origin="user")

    def discard_reply(self, key: str, item_key: str) -> None:
        self._commands.record_note(key, "user", review.REPLIES, review.without_draft(
            self._commands.last_note(key, review.REPLIES), item_key))

    def request_rework(self, key: str, summary: str, item_keys: list[str]) -> dict:
        """Feedback worth acting on becomes work for the pod: the items and the plan go on the ticket as a comment, they
        are marked handled, and the ticket goes back to refinement, where product and staff plan the change."""
        if not item_keys or not summary.strip():
            raise BoardError("name the items to act on and say what should change")
        items = [self._item(key, k) for k in dict.fromkeys(item_keys)]
        lines = "\n".join(f"- {review.quote(i, 200)}" for i in items)
        self._commands.add_comment(
            key, ROLE, f"Review feedback to address, from the pull request {self._url(key)}:\n{lines}\n\n"
                       f"What should change: {summary.strip()}"[:MAX_REWORK_COMMENT])
        self._mark_handled(key, [i["key"] for i in items])
        self._commands.move_stage(key, "in_refinement", ROLE, "reviewer feedback worth acting on")
        return {"moved_to": "in_refinement", "items": [i["key"] for i in items]}

    def draft(self, key: str, head: str, title: str, body: str) -> dict:
        """Write the pull request's title and description, for the commit the branch is at. The person still presses
        Dispatch; this is what that opens."""
        ticket = self._commands.get(key)
        if ticket is None or ticket.stage != "ready_to_dispatch":
            raise BoardError(f"{key} is not waiting to be dispatched")
        if not title.strip() or not body.strip():
            raise BoardError("a pull request needs a title and a description")
        self._commands.record_note(key, ROLE, review.DRAFT, review.draft_note(head, title, body))
        return {"drafted": True}
