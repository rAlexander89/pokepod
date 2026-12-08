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

There is no web page or endpoint for reading records. Use your Cloudflare sign-in:

```bash
npx wrangler d1 execute pokepod-telemetry --remote --command \
  "select nature, plan_model, count(*) n, avg(difference_percent) off from telemetry group by 1, 2"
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
