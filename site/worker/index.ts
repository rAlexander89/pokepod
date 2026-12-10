// The only server code on pokepod.ai: take a telemetry record, check it, store it. Records their senders chose to list
// can be read back through data.ts; the rest cannot be read over the web.
import { type Context, Hono, type MiddlewareHandler } from "hono";
import { bodyLimit } from "hono/body-limit";
import { type DataEnv, mountData } from "./data.ts";
import type { PairedArm } from "./payload.ts";
import {
  DAILY_CAP, EVAL_DAILY_CAP, INSTANCE_CAP, isEvalBatch, isPairedBatch, isPayload, PAIRED_DAILY_CAP, TOKEN_CAP, TOKEN_DAYS,
  TOKENS_PER_INSTANCE,
} from "./payload.ts";

interface Env extends DataEnv {
  LIMITER?: { limit(options: { key: string }): Promise<{ success: boolean }> };
}

const app = new Hono<{ Bindings: Env }>();

const guard: MiddlewareHandler<{ Bindings: Env }> = async (c, next) => {
  const who = c.req.header("cf-connecting-ip") ?? "local";
  if (c.env.LIMITER && !(await c.env.LIMITER.limit({ key: who })).success) return c.json({ error: "slow down" }, 429);
  // requiring JSON also means another website cannot post here from a visitor's browser without being allowed to
  if (!c.req.header("content-type")?.startsWith("application/json")) return c.json({ error: "send JSON" }, 415);
  await next();
};

async function fingerprint(token: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

const random = () => (crypto.randomUUID() + crypto.randomUUID()).replaceAll("-", "");

// counts one more of something today; false past the cap
async function underCap(db: D1Database, table: "instance_day" | "token_day", cap: number): Promise<boolean> {
  const today = await db.prepare(
    `insert into ${table} (day, issued) values (date('now'), 1) `
    + "on conflict (day) do update set issued = issued + 1 returning issued",
  ).first<{ issued: number }>();
  return !!today && today.issued <= cap;
}

// a random id for one copy of Pocket Pod, asked for the first time it shares
app.post("/v1/telemetry/instance", guard, async (c) => {
  if (!(await underCap(c.env.DB, "instance_day", INSTANCE_CAP))) return c.json({ error: "try again tomorrow" }, 429);
  const instance = random();
  await c.env.DB.prepare("insert into instance (hash, created_day, day) values (?, date('now'), date('now'))")
    .bind(await fingerprint(instance)).run();
  return c.json({ instance });
});

// sharing was turned off: the id stops working, with any tokens it holds. The answer is the same for an unknown id.
app.post("/v1/telemetry/instance/off", guard, async (c) => {
  const instance = await fingerprint(c.req.header("x-pokepod-instance") ?? "");
  await c.env.DB.prepare("update instance set off_day = date('now') where hash = ? and off_day is null").bind(instance).run();
  await c.env.DB.prepare("delete from telemetry_token where instance = ?").bind(instance).run();
  return c.body(null, 204);
});

// a token for one record, asked for when a prediction is made
app.post("/v1/telemetry/token", guard, async (c) => {
  const instance = await fingerprint(c.req.header("x-pokepod-instance") ?? "");
  const mine = await c.env.DB.prepare(
    "update instance set issued = case when day = date('now') then issued + 1 else 1 end, day = date('now') "
    + "where hash = ? and blocked = 0 and off_day is null returning issued",
  ).bind(instance).first<{ issued: number }>();
  if (!mine) return c.json({ error: "unknown instance" }, 400);
  if (mine.issued > TOKENS_PER_INSTANCE) return c.json({ error: "try again tomorrow" }, 429);
  if (!(await underCap(c.env.DB, "token_day", TOKEN_CAP))) return c.json({ error: "try again tomorrow" }, 429);
  const token = random();
  await c.env.DB.prepare("delete from telemetry_token where issued_day < date('now', ?)").bind(`-${TOKEN_DAYS} days`).run();
  await c.env.DB.prepare("insert into telemetry_token (hash, instance, issued_day) values (?, ?, date('now'))")
    .bind(await fingerprint(token), instance).run();
  return c.json({ token });
});

/**
 * A token handed to this copy, spent once, and one more of today's count taken. Null when all of that went through;
 * otherwise the answer to give. Checked in this order so posts without a token cannot use the day up.
 */
async function spendToken(
  c: Context<{ Bindings: Env }>, table: "telemetry_day" | "eval_day" | "paired_day", column: "accepted", cap: number, count: number,
): Promise<Response | null> {
  const hash = await fingerprint(c.req.header("x-pokepod-token") ?? "");
  const instance = await fingerprint(c.req.header("x-pokepod-instance") ?? "");
  const paired = await c.env.DB.prepare(
    "select 1 as ok from telemetry_token t join instance i on i.hash = t.instance "
    + "where t.hash = ? and t.instance = ? and i.blocked = 0 and i.off_day is null",
  ).bind(hash, instance).first();
  if (!paired) return c.json({ error: "no token" }, 400);
  const today = await c.env.DB.prepare(
    `insert into ${table} (day, ${column}) values (date('now'), ?) `
    + `on conflict (day) do update set ${column} = ${column} + excluded.${column} returning ${column}`,
  ).bind(count).first<{ accepted: number }>();
  if (!today || today.accepted > cap) return c.json({ error: "try again tomorrow" }, 429);
  // spent only now, and only once: of two posts with one token, one finds it gone
  if (!(await c.env.DB.prepare("delete from telemetry_token where hash = ? returning hash").bind(hash).first())) {
    return c.json({ error: "no token" }, 400);
  }
  return null;
}

app.post(
  "/v1/telemetry",
  guard,
  bodyLimit({ maxSize: 8 * 1024, onError: (c) => c.json({ error: "too large" }, 413) }),
  async (c) => {
    const body: unknown = await c.req.json().catch(() => null);
    if (!isPayload(body)) return c.json({ error: "not a Pocket Pod telemetry record" }, 400);
    const refused = await spendToken(c, "telemetry_day", "accepted", DAILY_CAP, 1);
    if (refused) return refused;
    // every value is bound to a placeholder: nothing a sender writes is ever part of the SQL
    await c.env.DB.prepare(
      "insert or ignore into telemetry (public, received_day, schema_version, nature, area, outcome, plan_model, plan_version, "
      + "plan_length, predicted_dev_model, actual_dev_model, model_switches, sent_back, unmeasured_runs, "
      + "difference_tokens, difference_percent, payload) values (?, date('now'), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
    ).bind(body.schema === 2 && body.public ? 1 : 0, body.schema, body.nature, body.area, body.outcome, body.plan.model, body.plan.version,
      body.plan.length_characters, body.predicted.dev_model, body.actual.dev_model, body.actual.model_switches,
      body.actual.sent_back, body.actual.unmeasured_runs, body.difference_tokens, body.difference_percent,
      JSON.stringify(body)).run();
    return c.body(null, 204);
  },
);

// results of a person's own evals: one token for a post of up to 100 runs, each counted against the day
app.post(
  "/v1/telemetry/evals",
  guard,
  bodyLimit({ maxSize: 48 * 1024, onError: (c) => c.json({ error: "too large" }, 413) }),
  async (c) => {
    const body: unknown = await c.req.json().catch(() => null);
    if (!isEvalBatch(body)) return c.json({ error: "not a Pocket Pod eval record" }, 400);
    const refused = await spendToken(c, "eval_day", "accepted", EVAL_DAILY_CAP, body.runs.length);
    if (refused) return refused;
    await c.env.DB.batch(body.runs.map((r) => c.env.DB.prepare(
      "insert into eval_run (received_day, nature, model, changed_roles, passed, new_input, output, cache_write, cache_read, "
      + "plan_steps, steps_not_needed) values (date('now'), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
    ).bind(r.nature, r.model, JSON.stringify(r.changed_roles), r.passed === null ? null : Number(r.passed),
      r.tokens.new_input, r.tokens.output, r.tokens.cache_write, r.tokens.cache_read, r.plan_steps, r.steps_not_needed)));
    return c.body(null, 204);
  },
);

// paired runs: the harness against plain Claude Code on one task, as numbers and words from fixed lists. One token for a post of up
// to 20, each counted against the day, like the evals above. Every value is bound to a placeholder.
const PAIRED_COLUMNS = ["new_input", "output", "cache_write", "cache_read", "cost", "seconds", "turns", "tool_calls", "files", "added",
  "removed", "tests", "render", "qa", "capped", "gave_up", "quality"];
const bit = (v: boolean | null) => (v === null ? null : Number(v));
const armValues = (a: PairedArm) => [a.tokens.new_input, a.tokens.output, a.tokens.cache_write, a.tokens.cache_read, a.cost_usd,
  a.seconds, a.turns, a.tool_calls, a.files_changed, a.lines_added, a.lines_removed, bit(a.tests_passed), bit(a.render_ok),
  bit(a.qa_passed), Number(a.capped), Number(a.gave_up), a.quality];
const PAIRED_INSERT = "insert into paired_run (received_day, nature, model, version, verdict, "
  + ["h", "n"].flatMap((p) => PAIRED_COLUMNS.map((c) => `${p}_${c}`)).join(", ") + ") values (date('now'), ?, ?, ?, ?, "
  + Array.from({ length: PAIRED_COLUMNS.length * 2 }, () => "?").join(", ") + ")";

app.post(
  "/v1/telemetry/paired",
  guard,
  bodyLimit({ maxSize: 24 * 1024, onError: (c) => c.json({ error: "too large" }, 413) }),
  async (c) => {
    const body: unknown = await c.req.json().catch(() => null);
    if (!isPairedBatch(body)) return c.json({ error: "not a Pocket Pod paired-run record" }, 400);
    const refused = await spendToken(c, "paired_day", "accepted", PAIRED_DAILY_CAP, body.runs.length);
    if (refused) return refused;
    await c.env.DB.batch(body.runs.map((r) => c.env.DB.prepare(PAIRED_INSERT)
      .bind(r.nature, r.model, r.version, r.verdict, ...armValues(r.harness), ...armValues(r.naked))));
    return c.body(null, 204);
  },
);

mountData(app as unknown as Hono<{ Bindings: DataEnv }>);

app.all("/v1/*", (c) => c.json({ error: "not found" }, 404));

export default app;
