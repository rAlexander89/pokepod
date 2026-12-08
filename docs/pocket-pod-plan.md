# Pocket Pod: refactor plan

Written 2026-12-05. Phases 0 to 5 are done on the `pocket-pod` branch.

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
  conflict check or to be brought up to date. At no other time.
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

### 4. pp-dev (done)
- A local branch in its own worktree under the runs folder, never pushed, rebuilt from `main` on every check.
- A QA-approved ticket is merged on top of those that already passed, and the tests run there. QA's own checks on the
  ticket's branch are unchanged; QA does not run again on `pp-dev`.
- A collision or a test failure flags the ticket for me and raises a notice naming the tickets involved.
- A ticket can be dispatched only after its current commit passed there.

### 5. Remove what belongs to the org (done)
| Today | Becomes | Meaning |
|---|---|---|
| `qa_approved` | `qa_approved` | Waiting to be tried in `pp-dev` |
| `merged` | `ready_to_dispatch` | Passed in `pp-dev`. Waiting for me |
| `regression`, `performance` | removed | There is no deployed copy to check |
| stacked tickets | see "Stacked PRs" | Done |
| `deployed` | `dispatched`, then `done` | PR open on the org repo, then merged by the org |

- Remove deploy watching, prod promotion, sprint closing and carry-over (sync already follows Jira's sprints), the
  merge bot, and the local merge that runs `git checkout main`.
- Tickets that were in `deployed` become `done`. Agent instructions lost their dev-deploy and sprint-regression sections.

### 5b. Stacked PRs (done)
- A ticket that depends on one unfinished ticket branches from that ticket's `pp-<KEY>` branch and records the parent.
- Its PR targets the parent's branch, and is dispatched only after the parent's PR is. When the org merges the parent,
  a "Retarget to main" button appears on the child (never automatic). Cards and the PR card say "Stacked on X" or
  "Targets main".

### 6. Internal PR page
- Diff with line comments from the bots, review threads and verdicts, stored in SQLite.

### 6b. The PR agent (done for GitHub)
- A seeded agent, `pr_agent`, is the point of contact with the source control. At `ready_to_dispatch` it drafts the pull
  request's title and description. At `dispatched` it answers reviewers: a reply with a reason for what it declines; for
  what is worth doing, a ticket comment and a move back to `in_refinement`.
- The harness reads the pull request each cycle and writes what it finds as notes on the ticket (`review_items`,
  `review_state`, `review_handled`, `pr_draft`). The agent runs only when there is something new for it.
- A follow-up on a ticket with an open pull request pushes to it, comments, and asks the reviewers to look again.
- The first pull request is still the person's button. Replies are drafts the person posts (`agents.pr_replies:
  "ask"`, the default) or are sent by the agent (`"auto"`); follow-up pushes and merging main in follow the same setting.
- No round limit. The loop runs until GitHub says the pull request meets the repo's merge requirements
  (`mergeStateStatus`, with the rulesets and branch protection read to say what is missing). Failing required checks are
  work for the pod like a reviewer's comment. Only pull requests that point straight at main are followed.- Product rounds are counted per stay in refinement, so a ticket sent back from review is not blocked by earlier rounds.
- Not followed, on purpose: GitLab, and pull requests that do not point straight at main (stacked ones join once they
  are retargeted).
- A pull request that is merged or closed ends the ticket's work at once, from any stage: the agent runs on the ticket
  are stopped (found by their run folder), the gateway refuses any call still in flight, and passes, triage and pushes
  skip it. Merged: `done`. Closed: flagged `needs-human`; reopening it, and a person clearing the flag, resumes.

### 6c. Working on the internal pull request without touching the external one
A category, not one feature: everything a person or agent does to the ticket's branch on this machine has to be safe to do
without changing what the org sees. The rule behind it: **a branch that is local can be rewritten; once it is pushed or has
a pull request, it only ever grows.**
- Done: the commit tool always adds the ticket key; `reword_commit` and `squash_branch` for dev; pokepod repairs a missing
  key itself. All go through one guard (own branch, unpushed, no pull request, not mid-merge) and none can force-push.
- To come, in the same shape: dropping a file committed by mistake; splitting or reordering commits; and, once a pull
  request exists, an internal working copy that can be tidied freely while the pushed branch only receives new commits
  (so a squash is something the org does when it merges, not something pokepod does to the open pull request).

### 7. Handoff and after
- Dispatch moves the org ticket to "ready for review".
- CI failures on the open pull request come back into the pod too (review comments already do: see 6b).
- Internal records for spikes and technical discussions.
- Stop mirroring internal stages to the org board.

## Open decisions

| Question | Proposed |
|---|---|
| Dispatch by button, or automatic? | Button |
| Handle org review comments and CI failures after handoff? | Yes |
| Who moves the org ticket to "in progress"? | I do, and that starts the pod |
| Rename the old `agent/<KEY>` branches in the work repo? | Yes |
| Where does a dependent ticket branch from? | Its one unfinished prerequisite's branch, once that passed pp-dev (decided, built) |

## Check before using it at work

My employer allows AI tools to read this code, and PRs under my name that agents wrote.
