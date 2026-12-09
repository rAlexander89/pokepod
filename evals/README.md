# Evals

Two questions, kept apart:

1. **Was this ticket's work worth what it cost?** Asked about real tickets, after the fact.
2. **Did this change to a prompt, model or step make Pokepod better?** Asked on fixed cases, before you trust it.

This builds on `docs/evals-and-guardrails-plan.md` (branch `evals-guardrails-plan`). The two scripts here work today.
Everything else is a proposal.

## Three layers

| Layer | When it runs | Cost | Answers |
|---|---|---|---|
| Measure | every ticket, from what is already recorded | none | where the tokens went, how often work looped or came back |
| Judge | when you ask, on tickets the measures single out | one model call per ticket | which plan steps and which parts of the diff were not needed |
| Replay | when you change an agent | a full run per case | whether the change is better, and whether a step earns its cost |

### Measure: `ticket_report.py`

    python evals/ticket_report.py path/to/pokepod.sqlite

Per ticket: cost by role, planning's share, QA runs, the files the planners read, how many of those dev used, and what
dev edited. `--json` lists the files.

Read it with care. A file read and not used is not proof of waste, and a ticket that touches one file will always make
a thorough planner look expensive.

### Judge: was the plan bigger than the work?

A transcript says what an agent opened, not why. Two small additions would let a judge answer properly:

- **The planner declares its plan as steps:** what to do, which files it expects to touch, and what each investigation
  is meant to settle.
- **Dev reports against those steps** when it finishes: done, not needed, or missing from the plan. One tool call.

The judge then gets the ticket, the steps, dev's report and the diff, and returns for each step *needed*, *not needed*
or *harmful*, plus any change in the diff the ticket did not ask for. It never judges its own run.

**Do not trust it until it agrees with you.** Add one question when a ticket finishes: *the plan was: about right, more
than needed, or missed something.* After about 20 answers, compare. Use the judge on its own only if it mostly agrees.

### Replay: cases from GitHub issues, `harvest_issues.py`

    python evals/harvest_issues.py list
    python evals/harvest_issues.py verify 12 23 --python .venv/bin/python

A case is the issue text, the commit before the fix, and the fix's tests, which the agent never sees. `verify` keeps it
only if those tests fail before the fix and pass after.

**Proven is not the same as fair.** A test that imports a function the fix introduced fails any other correct solution.
So sort by the nature of the issue:

| Issue | Scored by |
|---|---|
| Bug, with a test that goes through the app's existing surface (a page, a command, an existing function) | the hidden test |
| Feature, or a test tied to new names | the judge, with the issue as the rubric |
| Look and wording | a person, with before and after screenshots |
| One pull request for several issues | split by hand, or leave out |

**The test of whether planning is needed:** run the same case with the planners on and off, three times each, and
compare pass rate and cost. Intake already chooses which planners run, so this also scores intake's choice. It is the
only way here to show a step caused a better result; the other layers only suggest it.

Cases are written to `evals/cases/`, which git ignores. A case from a private repo stays on your machine.

## What to start recording

Without these, two runs cannot be compared:

- the agent's prompt version and model on **every run** (today only a token prediction keeps them)
- the branch commit before and after each run
- what the run ended in: approved, sent back, flagged, or nothing
- the plan's steps and dev's report on them

## Order

1. Record the four things above. Cheap, and history cannot be recovered later.
2. Plan steps, dev's report, and your one-click answer.
3. The judge, on demand.
4. The replay runner (`pokepod eval run`), starting with the proven bug cases. It shows the expected cost and asks first.

## Your own evals: `pokepod eval`

Everything here stays on your machine. Cases and runs are stored in your own database.

    pokepod eval add --title "Fix the login 500" --brief-file task.txt --start <commit> --test-cmd "pytest tests/x.py"
    pokepod eval add --from-issue-file evals/cases/issue-12.json     # a case `harvest_issues.py verify` proved
    pokepod eval list
    pokepod eval run --variant base --repeat 3                        # shows the expected cost, asks first
    pokepod eval run --variant terse --dev-prompt-file my-dev.md      # the same cases with your own dev prompt
    pokepod eval results --against base terse

A run checks out the repo at the case's commit in a throwaway worktree, gives dev the task, then runs the test command
(after copying in any hidden test files from the fix commit, which dev never sees). It never touches the board, a ticket's
branch or your main checkout. Only dev is replayed for now, so plan-step counts stay at zero. A case with no test command
is not scored; it is kept for a judge.

Sharing is optional, one share at a time, with no sign-in and no name: `pokepod eval share`, or the button on the Evals page. Both
show exactly what would be sent first. A share uses a one-time anonymous id that ends straight after, so nothing links one share
to another. Shared runs are listed at pokepod.ai/data. Case text, prompt text, setup names and code are never in it. Fewer than 3 checked runs of a variant are marked as too few to say much.

Built: the records (plan steps by category, Dev's work log, QA plan and results, the review after merge), the QA planner and work review agents, and the numbers on the Tokens page (`domain/delivery/worklog.py`).
Not built: replaying the planners and QA, the judge, and calibrating the review agent against your own answers.