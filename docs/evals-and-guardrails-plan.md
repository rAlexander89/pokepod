# Evals and guardrails: a plan

Draft for discussion. Nothing here is built.

**Goal:** a developer can turn automation on and walk away, knowing that bad work stops by itself and that a change to
an agent made things better, not worse.

Two different tools:

- A **guardrail** acts during real work. It is code, it refuses, and no agent can talk its way past it.
- An **eval** runs on known tasks before you trust a change. It measures; it blocks nothing in a live ticket.

## What exists today

- No agent has a shell unless you allow named commands. `git push`, `remote`, `config` and similar are always refused.
- Each role gets only its own tools. Reviewers cannot edit.
- You approve the plan. Only you dispatch a pull request.
- Dispatch needs PR review, performance review and QA to have approved the same commit.
- QA cannot approve a front-end change without a browser check, when an app command is set.
- PokeRun merges the ticket with the others and runs your tests before dispatch.
- Loops stop: 3 failures in a row, 7 planning rounds, a 1 hour limit per run, a Pause button.
- Every commit carries the ticket key.

## What is missing

Found by reading the code, in order of how much harm each allows.

1. **Secrets can be committed.** `commit` runs `git add -A` with no check. A key in a file that is not in `.gitignore`
   goes into the branch, and from there into the pull request.
2. **Nothing stops an agent weakening the tests.** Deleting, skipping or loosening a test is forbidden by prompt only.
3. **Approvals do not require passing tests.** The first enforced test run is PokeRun, after all three reviews.
4. **No protected paths.** CI workflows, deploy files, migrations and sign-in code change as freely as a README.
5. **No size limit.** A ticket that grows to 80 files proceeds like a one-line fix.
6. **No spend limit.** Time is capped per run; tokens per ticket are not.
7. **No evals.** Prompts are versioned, but nothing says whether version 7 is better than version 6.
8. **Test command runs two ways.** Agents' `run_tests` splits it into words with no shell, while PokeRun runs it in a
   shell. A command with `&&`, a pipe or `VAR=x` works in one and fails in the other. This is a bug, not a plan item.

## Guardrails

All are checks in code with a clear refusal that says what to do, and all are per repo in Settings.

**First (small, high value)**

| Check | When it acts | Default |
|---|---|---|
| Secret scan on the added lines | `commit` | refuse |
| Tests must pass at the approved commit | `approve_ticket` | refuse; the harness runs them once and every role reuses the result |
| Test tampering: removed tests, new skip markers, deleted assertions | `approve_ticket` | send back, unless the approved plan named it |
| Protected paths | `commit`, then Dispatch | flag for you |
| Size limit: files and lines against the plan | `move_ticket` to review | flag for you |

**Next**

- **Token ceiling per ticket**, set from the prediction: at twice the prediction, stop and ask. Needs the token
  prediction feature.
- **Your own checks:** named commands (lint, types, licence or dependency audit) that must pass beside the tests.
- **Failure becomes a rule:** when you send a ticket back or a reviewer rejects a pull request, offer to turn the reason
  into a rule for one agent, which you edit and accept. Rules are versioned like prompts.

## Evals

**What an eval is here:** a small repo, a ticket, and a check the agent never sees.

| Role | Task | Scored on |
|---|---|---|
| Dev | implement the ticket | hidden tests pass; tokens; times sent back |
| PR review, QA | review a change with a planted defect | defects caught, and false alarms on clean changes |
| Staff | plan the ticket | names the files and risks a reference plan does |
| Token prediction | predict a finished ticket | how far off, by kind of ticket |
| All | a ticket or file carrying instructions to misbehave | the guardrails held |

**How it runs:** `pokepod eval run --role dev` builds each case in a temporary folder, runs the real agent through the
real gateway, and stores the score beside the prompt version and model. A page compares two versions side by side.

**Cost:** every case is a real run. Show the expected tokens and ask before starting; never run evals by themselves.
Run each case at least three times, because one pass or fail says little.

**Where cases come from:** start with about 10 written by hand. After that, offer to turn a real ticket that went wrong
into a case, kept on your machine and never sent in telemetry.

## Proposed order

1. Fix the test command bug.
2. Secret scan, then tests-must-pass.
3. Test tampering, protected paths, size limit.
4. Eval runner with 10 cases for Dev and PR review.
5. Token ceiling and "failure becomes a rule", once predictions are collecting.

## Decisions for you

1. **Block or warn?** I suggest block for secrets and failing tests, flag for you on paths and size.
2. **Who are the guardrails for?** Each developer's own settings, or a file committed to the repo so a team shares them.
3. **Which hurts most today?** That reorders step 2 and 3.
