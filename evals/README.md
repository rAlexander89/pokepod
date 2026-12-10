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
## Paired runs: the harness against plain Claude Code

Question: does Pokepod's set-up (its prompts, planner, tool grants and notes about your app) get better work, or save tokens,
than Claude Code given the same task with none of that? A paired run works one task down two paths from the same commit, each
in a throwaway checkout, and measures both the same way.

```
pokepod eval paired run --ticket PROJ-12        # or --title/--brief/--start for a task you type
pokepod eval paired show 3 --patch              # blind: the two results as A and B
pokepod eval paired verdict 3 A --score-a 4 --score-b 2
pokepod eval paired list                        # totals: wins, token and time ratios, pass rates, by kind and app
pokepod eval paired export                      # everything as JSON, for your own analysis
pokepod eval paired adopt 3 harness PROJ-12     # carry on from one result; the other is kept
```

The same things are on **Evals > Paired runs** and, once paired runs are on, on each ticket page ("Run paired").

**The two paths.** *Harness*: staff plans (read-only), then dev works, each with Pokepod's own prompt, tool grants limited to
the read-only git tools and the test tool, and the scout's notes about the app. They run one after the other. *Plain*: Claude
Code with the ticket's title and text and nothing else of ours: no prompt, no plan, no app notes, no fix memory, no tools from
our gateway and no connectors. It can read and edit files, read git history and run the one project test command, as dev can. Both use
the same model setting, the same timeout and token cap, and neither pushes, opens a pull request, comments on the tracker or
touches your board or main checkout.

**The same ground for both.** Neither path loads your Claude Code settings, hooks, plugins, skills, memory or your own
`CLAUDE.md`, and nor do the settings files in the repo: what a run may do comes from Pokepod alone. The repo's own
`CLAUDE.md` (and `.claude/CLAUDE.md`) is part of "Claude Code on this repo", so both paths are given its text (without `@`
imports or `CLAUDE.md` files in subfolders). Pushes are denied, and the plain path, which has a little shell, is started
with git transport switched off and no SSH agent or GitHub token. Your organisation's managed settings still apply. The
test command runs code the agent may have written, so this is not a sandbox.

**Measured by the same code.** Tokens by kind, dollars, time, turns, tool calls, files and lines changed, files outside the task's
area, new tests, the project's test command, and an independent check: one judge agent, with the same prompt for both, that
reads the task, the checks and the diff and is not told which path made it. You then judge the two as A and B, with the order of
the labels drawn at random, before anything that would name them (tokens, time, each agent's closing words) is shown.

**Agents at once.** At most 2 are live in a paired run, one from each path; a path's own agents never overlap. Each live agent
also takes one place under the normal limit on agent runs, so a paired run never lets other tickets go over it. With one place
free, the paths take turns. This is enforced in code (`PairedGate`) and tested.

**Cost.** A paired run costs about twice a normal run of the same task, plus the judge. It is off until you turn it on, and a
weekly cap (3 by default) limits how many can start.

**Limits, plainly.**
- One ticket is an anecdote. A model's answers vary from run to run. Run many, of different kinds, on the same model, before reading anything into the totals; the page says "too few judged runs" until you have enough.
- The plain path is not a strawman, but it is not the whole of Claude Code either: it has no connectors and only read-only git, `ls` and the test command as shell. That is meant to keep it from pushing or reaching outside the checkout (file tools are held inside it where your Claude Code has `--restricted`); it also means it cannot try things the harness's dev cannot.
- The harness path here is plan then dev. The board's later steps (QA, review, send-backs, fix memory) are not replayed, as in the single-agent evals above. A harness that does well on those steps is not credited for them.
- The token cap is checked between agents and after a path, not mid-run: the timeout is the hard stop. A path that goes over is marked as capped.
- The independent check is one model's opinion, the same for both paths, and can be wrong. The render check is not run in paired runs yet (it shows as not checked).
- The blind verdict is yours, so it is only as good as your reading of two diffs. Scores from 1 to 5 are optional.
- Tokens count new input, output and cache writes, not cache reads; dollars come from Claude Code's own report when it gives one.

**Sharing.** Optional, previewed and one share at a time, like the evals above, from the Evals page. A paired run shares numbers and
categories only: per path the tokens, dollars, time, turns, tool calls, files and lines changed, whether the tests, render and
independent checks passed, whether it was capped or gave up and your optional score; and the kind of work, the model, the
Pokepod version and your verdict. Never a ticket's text, title, key, diff, summary, your reasons, a file, repo or app name or a
path. The server works out the ratios. If the server has no address for paired runs yet, they stay unshared and nothing else is
affected. See pokepod.ai/privacy.

## Dev's note on the plan

When Dev finishes it calls `record_work` once. The record is the one thing three places read:

- **The pull request.** It is posted as one comment, "Dev note", that says in a line whether Dev followed the plan, found a
  better way, found a hidden bug or surprise, or disagreed with it, then each step with a reason. On a rework the new note says
  what changed since the last and names what that one said. The ticket page shows it beside the plan.
- **Per step**, Dev says `done`, `changed` (done differently), `not_needed`, `disagreed` (not done) or `disagreed_done`. Each but
  `done` carries a one-line why. Work the plan did not ask for is step 0, `added`, with its why. The overall word must fit the
  steps: a step marked disagreed makes the overall `disagreed`; `followed` cannot sit beside a changed or added step.
- **A step Dev refused is a flag** for the person ("Dev did not do plan step 2"), with Dev's reason and two answers. One it did
  anyway is noted and nothing waits. The QA planner and the work reviewer are told Dev's word and its note.
- **A Dev run that ends well without recording** is noted; the next run is told so; the second such run flags the ticket.
- Credentials are taken out of the words before they are kept or posted (`domain/shared/redaction.py`). That finds anything
  shaped like a key, a token or `NAME=value` for a secret-looking name. It cannot know a value that looks like ordinary text.

### What is counted

`ticket_report.py` shows each ticket's overall word, the steps Dev called not needed against the plan, and the steps it disagreed
with. The Evals page counts the same over the board's tickets, beside the share of plan steps called not needed, work not in the
plan, and **how far the work review agrees with Dev** step by step. Where the review calls a step not needed and Dev said it
did it as planned, that is Dev missing a too-big plan, and it is counted apart. Where Dev says `disagreed` and the review sides
with Dev, read it as a plan failure, not a Dev failure. This is the Judge layer above, built from Dev's side; the judge that
scores a diff without Dev's word is still not built.

On replays (`pokepod eval run`) Dev has no plan, so it is asked to end with `Outcome: followed|better_way|found_bug|disagreed`
and a reason, and that word is kept with the run. `pokepod eval results` and the Evals page show it per variant, so a prompt
change can be compared on how often Dev finds a better way or disagrees, beside the pass rate. It is Dev's word about the
task, not about a plan.

**None of this is shared.** What a share sends has not changed: categories and counts of plan steps, as before, and for eval
runs the fields it always had. Dev's words, its reasons and its overall word stay on the machine. (Sharing counts of the
overall word would need the server to accept a new field; that is a decision for later.)

## Outcomes by git blame (exploratory)

The question: do the lines Dev wrote last? Merged changes are followed, at 7, 30 and 90 days after the merge, and
`pokepod outcomes check` (or `show`) reads git and prints the numbers; the Evals page shows what was last read.
Nothing leaves the machine.

For each merged ticket whose Dev record lists its commits:

- **Written**: the lines those commits added.
- **Still there**: lines `git blame -w -M -C` at the repo as it was that many days after the merge still gives to Dev's commits.
  Whitespace changes and lines that moved or were copied are followed, and a bulk commit listed in `.git-blame-ignore-revs` does
  not take lines from Dev.
- **Rewritten**: lines of Dev's that a later commit removed, from `git diff -w` of each later commit and blame of its parent.
- **Fix commits**: later commits that removed some of Dev's lines and whose message says fix, bug, revert or regression.
- **Could not be traced**: lines in files that are gone or cannot be blamed at that date. They are shown next to the rates, not
  inside them.
- The rows are grouped by Dev's overall word and by the model Dev ran on, summed in lines so a large change weighs more.

What a scripted repo shows (`tests/adapters/test_blame_outcomes.py`): an untouched line survives; a reformat does not count as a
rewrite; a refactor that changes a line does; a fix and a revert are counted as fix commits; an ignored bulk commit gives the
lines back; a removed file is untraceable and left out of the rates.

What is not known yet, and why to be careful:

- **Squash merges.** If a pull request is squash-merged, Dev's own commit ids are not in main and the blame points at the squash
  commit. Such a change is recorded as "not in this repo" and counted apart; nothing is guessed. Only changes merged with their
  commits intact are followed today.
- **A rewrite is not a failure.** A refactor, a rename or a feature that grows the same function takes lines without the first
  change being bad. Fix commits are found by their words, so a quiet fix is not seen and a message that says "fix" about something
  else is. Small groups mean nothing.
- **Survival is not the aim.** Code worth deleting is better deleted. Compare groups, over many tickets, and expect it to say
  something only about big differences.
- **No result yet.** Nothing here has run on a real board for long enough to say whether "found a better way" or "disagreed"
  notes predict code that lasts. When it has, write here what held up and what was noise.
