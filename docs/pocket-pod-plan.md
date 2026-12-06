# Pocket Pod: refactor plan

Written 2026-12-05. Phases 0 to 3 are done on the `pocket-pod` branch.

## What we are building

One developer's private team of agents, working between "in progress" and "ready for review" on the org's Jira board.

    org Jira (my tickets) -> internal board -> discovery, spikes, tech discussion
      -> dev -> internal PR, bot review, QA -> pp-dev check
      -> I dispatch a real PR -> org ticket moves to "ready for review"

## Rules

- Pocket Pod never merges into the org repo and never deploys.
- Nothing leaves the machine unless I dispatch it, apart from what agents send to Claude.
- Ticket branches are `pp-<KEY>`. `pp-dev` is internal and never pushed.
- Org `main` is fetched when a ticket branch is created, and when a PR being dispatched (or already open) needs a
  conflict check or rebase. At no other time.
- Pocket Pod never changes the checkout in my own repo folder.

## Phases

Each phase ends with all tests passing and its own commit.

### 0. Checkpoint (done)
- Committed on `plugins`; the refactor is on `pocket-pod`.

### 1. No automatic push or merge (done)
- The harness opens and merges nothing. "Dispatch PR" pushes the branch and opens the pull request.

### 2. Reviewers can see the change (done, not yet seen in a live run)
- `get_diff` for PR review, performance review, QA and performance.

### 3. Fetch and conflict rules (done)
- A new branch starts from a freshly fetched `main`. Dev runs, diffs and reviews fetch nothing.
- Dispatch fetches and checks. A branch that still applies goes out as is.
- On conflict, `main` is merged into the ticket's worktree (a merge, not a rebase: no force push is ever needed),
  the ticket goes back to dev with the conflicted files, and review and QA run again.

### 4 and 5 together: pp-dev and the new end of the pipeline (design, for review)

They are one change, because both decide what happens after QA approves.

| Today | Proposed | Meaning |
|---|---|---|
| `qa_approved` | `qa_approved` | Waiting to be tried in `pp-dev` |
| `merged` | `ready_to_dispatch` | Merged into `pp-dev` and the tests pass there. Waiting for me |
| `regression`, `performance` | removed | There is no deployed copy to check |
| `deployed` | `dispatched`, then `done` | PR open on the org repo, then merged by the org |

- `pp-dev` is a local branch in its own worktree under the runs folder, never pushed. It replaces the local merge
  that runs `git checkout main` in my repo folder.
- A ticket that conflicts with another in `pp-dev`, or breaks the tests there, is flagged **needs-human** with the
  files. Dev cannot fix it alone: merging `pp-dev` into the ticket branch would put other tickets' commits in its PR.
- `pp-dev` can be rebuilt from `main` plus the open tickets.
- Removed: deploy watching, prod promotion, sprint closing and carry-over, and the merge bot.
- Tickets now in `deployed` become `done`.
- The agents' instructions lose their dev-deploy and sprint-regression sections.

### 6. Internal PR page
- Diff with line comments from the bots, review threads and verdicts, stored in SQLite.

### 7. Handoff and after
- Dispatch moves the org ticket to "ready for review".
- Org review comments and CI failures come back into the pod, are fixed on the same branch and pushed again.
- Internal records for spikes and technical discussions.
- Stop mirroring internal stages to the org board.

## Open decisions

| Question | Proposed |
|---|---|
| Dispatch by button, or automatic? | Button |
| Handle org review comments and CI failures after handoff? | Yes |
| Who moves the org ticket to "in progress"? | I do, and that starts the pod |
| Rename the old `agent/FKST-*` branches in Fokist? | Yes |
| After `pp-dev`, should QA also run the app from it, or are the tests enough? | Tests only, to save tokens |
| Where does a dependent ticket branch from? | The branch of the ticket it depends on, noted in its PR |

## Check before using it at work

My employer allows AI tools to read this code, and PRs under my name that agents wrote.
