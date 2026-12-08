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

The endpoint takes no key, so anyone can post records that fit the shape. Treat the numbers as estimates, not proof.
