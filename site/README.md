# pokepod.ai

The splash page (Astro) and the telemetry endpoint (Hono), deployed as one Cloudflare Worker with a D1 database.

```bash
npm install
npm test          # the endpoint: what it accepts and refuses
npm run dev       # build, set up a local database, serve on http://localhost:8787
```

## Deploy

The first time:

```bash
npx wrangler login
npx wrangler d1 create pokepod-telemetry     # put the printed database_id in wrangler.jsonc
npm run deploy                               # attaches pokepod.ai
```

After that, `npm run deploy`.

## Read the data

Records their senders chose to list are public: `/data` shows the latest 100 and offers this month and last month as
files (`/v1/data/recent`, `/v1/data/this-month`, `/v1/data/last-month`). For everything, use your Cloudflare sign-in:

```bash
npx wrangler d1 execute pokepod-telemetry --remote --command \
  "select nature, plan_model, count(*) n, avg(difference_percent) off from telemetry group by 1, 2"
```

Two views split a record by who each number came from: `telemetry_agents` (runs and tokens per agent) and
`telemetry_steps` (per kind of work: what the planner planned, what Dev did with it, what the work review rejected).

```sh
npx wrangler d1 execute pokepod-telemetry --remote --command \
  "select agent, count(*) records, sum(tokens) tokens from telemetry_agents group by 1 order by 3 desc"
npx wrangler d1 execute pokepod-telemetry --remote --command \
  "select kind, sum(planner_planned) planned, sum(dev_not_needed) dev_skipped, sum(review_not_needed) review_rejected from telemetry_steps group by 1"
```

## The contract

`worker/payload.ts` accepts exactly what `telemetry_payload` builds in `src/pokepod/domain/execution/prediction.py`.
`src/data/sample.json` is that function's own output: the tests post it, and the privacy page shows it. Change both
together.

## What protects the endpoint

- **Injection:** only exact fields with fixed words and bounded numbers are accepted, and every value is bound to a
  placeholder.
- **Junk:** the differences must match the token counts; bodies over 8 KB are refused.
- **Spam:** 30 posts a minute per address (approximate, counted per Cloudflare location), identical records kept once a
  day, and at most `DAILY_CAP` accepted a day.
- **After deploying,** add the one rate limiting rule the free plan allows (Security, WAF, Rate limiting rules) on the
  path `/v1/telemetry`.

The endpoint takes no key, because an open-source client cannot keep one. Someone patient can still post believable fake
records, so treat the numbers as estimates, not proof.

## Keeping the public addresses cheap

The server reads the records at most once per list per time limit (10 seconds for the latest, 1 hour for this month, a day
for last month) into a snapshot, answers are cached at the edge, no parameters are accepted, and each sender is rate
limited. A flood still counts as Worker requests. On the free plan that ends in errors, not charges; on a paid plan, add a
rate limiting rule for `/v1/*` in the Cloudflare dashboard (Security, WAF), which stops requests before they reach the
Worker.
