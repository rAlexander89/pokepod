# Pocket Pod: refactor plan

Draft for review. Written 2026-12-05.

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

### 0. Checkpoint
- Commit the uncommitted work: new board, live job status, local-repo push guard, `pp-` branches, and phase 1.
- Create the refactor branch from that commit.

### 1. No automatic push or merge (written, not yet committed or running)
- The harness cycle no longer opens or merges pull requests. A "Dispatch PR" button does the opening.
- Left to do: run the plugin and example tests; restart the server; update the docs and agent prompts that still
  say the harness merges.

### 2. Reviewers can see the change
- `get_diff` tool for PR review, performance review, QA and performance.
- Done when a review run's log shows it read the diff.

### 3. Fetch and rebase rules
- Today: fetch and rebase before every dev run; fetch on every diff; no fetch when a branch is created.
- Change to the two moments under Rules.
- Clean rebase: tests, then QA again. Conflicts: dev resolves, then review and QA again.

### 4. pp-dev
- A `pp-dev` branch in its own worktree under the runs folder.
- A ticket that passes QA merges into it; QA runs the app from it.
- A collision sends the later ticket back to dev. `pp-dev` can be rebuilt from `main` plus open tickets.
- Replaces the local merge that runs `git checkout main` in my repo folder.

### 5. Remove what belongs to the org
- Deploy watching, regression on the deployed dev site, prod promotion, sprint closing and carry-over.
- The stages `merged`, `regression`, `performance` and `deployed` need new meanings or removal. This touches the
  stage machine, the database, the board lanes and many tests, so it gets its own design note first.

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
| Where does a dependent ticket branch from? | The branch of the ticket it depends on, noted in its PR |

## Check before using it at work

My employer allows AI tools to read this code, and PRs under my name that agents wrote.
