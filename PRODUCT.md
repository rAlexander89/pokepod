# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

One developer on a Mac, supervising a team of AI agents that work the tickets assigned to them. They open pokepod to
see what the agents are doing, unblock what needs a person, and decide when a pull request goes out. Desktop first.

## Product Purpose

pokepod (short for Pocket Pod) is a developer's own pocket pod: it takes their tickets from the organization's Jira
board and does the work between "in progress" and "ready for review" (refinement, development, bot review, QA), then
dispatches a real pull request. Success is pull requests the organization accepts, with little of the person's
attention, at a token cost they can see.

## Positioning

It runs on one developer's machine, with its own board and branches, inside a team that has not adopted it. It never
merges or deploys. Nothing reaches the organization's repo until the person dispatches it.

## Operating Context

- Screens: pipeline board, backlog, sprints, ticket detail, token usage, agent definitions, activity (runs, Jira queue,
  notifications), settings (connections, repos and boards).
- Agents: product, staff, dev, PR review, performance review, QA, performance, triage. At most one dev works at a time.
- Tickets carry flags (needs-human, blocked) that only the person clears.
- Pages update live over a server-sent event stream.

## Capabilities and Constraints

- Python, FastAPI, Jinja templates, Alpine.js. MVVM: templates read only their view model and hold no logic beyond
  presentation. No HTML is built in Python.
- Not a desktop app; it runs in the browser.
- Token usage is recorded per run, ticket, sprint, agent and stage.

## Brand Commitments

- Name: pokepod, "Pocket Pod".
- Binding visual reference, chosen by the user, to be followed closely: the TaskLoop dashboard,
  https://cdn.dribbble.com/userupload/49056597/file/8fd7e7b64dd99833a2b41d79e1e5a337.png (three columns, soft lavender
  grey, rounded cards, hero card). Agents appear where the reference shows people.

## Evidence on Hand

Real data in the local database: one closed sprint, 10 tickets, 275 agent runs with token counts. No logo,
illustrations or avatars exist; none are to be invented without the user's approval.

## Product Principles

- Show what needs the person first.
- Never show a number or status the system did not record.
- Say why a ticket is not moving.
