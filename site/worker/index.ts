// The only server code on pokepod.ai: take a telemetry record, check it, store it. There is no way to read records
// back over the web.
import { Hono } from "hono";
import { bodyLimit } from "hono/body-limit";
import { isPayload } from "./payload.ts";

interface Env {
  DB: D1Database;
  LIMITER?: { limit(options: { key: string }): Promise<{ success: boolean }> };
}

// Far above what real use would send for a long while. Past it, senders are told to try later, so nothing real is lost.
export const DAILY_CAP = 5000;

const app = new Hono<{ Bindings: Env }>();

app.post(
  "/v1/telemetry",
  async (c, next) => {
    const who = c.req.header("cf-connecting-ip") ?? "local";
    if (c.env.LIMITER && !(await c.env.LIMITER.limit({ key: who })).success) return c.json({ error: "slow down" }, 429);
    // requiring JSON also means another website cannot post here from a visitor's browser without being allowed to
    if (!c.req.header("content-type")?.startsWith("application/json")) return c.json({ error: "send JSON" }, 415);
    await next();
  },
  bodyLimit({ maxSize: 8 * 1024, onError: (c) => c.json({ error: "too large" }, 413) }),
  async (c) => {
    const body: unknown = await c.req.json().catch(() => null);
    if (!isPayload(body)) return c.json({ error: "not a Pocket Pod telemetry record" }, 400);
    const today = await c.env.DB.prepare(
      "insert into telemetry_day (day, accepted) values (date('now'), 1) "
      + "on conflict (day) do update set accepted = accepted + 1 returning accepted",
    ).first<{ accepted: number }>();
    if (!today || today.accepted > DAILY_CAP) return c.json({ error: "try again tomorrow" }, 429);
    // every value is bound to a placeholder: nothing a sender writes is ever part of the SQL
    await c.env.DB.prepare(
      "insert or ignore into telemetry (received_day, schema_version, nature, area, outcome, plan_model, plan_version, "
      + "plan_length, predicted_dev_model, actual_dev_model, model_switches, sent_back, unmeasured_runs, "
      + "difference_tokens, difference_percent, payload) values (date('now'), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
    ).bind(body.schema, body.nature, body.area, body.outcome, body.plan.model, body.plan.version,
      body.plan.length_characters, body.predicted.dev_model, body.actual.dev_model, body.actual.model_switches,
      body.actual.sent_back, body.actual.unmeasured_runs, body.difference_tokens, body.difference_percent,
      JSON.stringify(body)).run();
    return c.body(null, 204);
  },
);

app.all("/v1/*", (c) => c.json({ error: "not found" }, 404));

export default app;
