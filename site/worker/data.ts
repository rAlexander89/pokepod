// The public side of the telemetry: the latest records, and this month's and last month's as downloads. Only records whose
// sender chose to be listed.
//
// Anyone can call these, so the cost of a call has to stay small and fixed whoever calls and however often:
//   - the database is read in full at most once per list per `ttl`, into a snapshot; a request reads only the snapshot
//   - answers are cached at Cloudflare's edge, so most requests never reach the database at all
//   - nothing a caller sends changes the query: no parameters are accepted
//   - each sender is limited, downloads more tightly
import type { Context, Hono } from "hono";

export interface Limiter { limit(options: { key: string }): Promise<{ success: boolean }> }
export interface DataEnv { DB: D1Database; READS?: Limiter; DOWNLOADS?: Limiter }

export const LATEST = 100;
export const PER_PART = 500;
export const MAX_PARTS = 40; // 20,000 records in one month's download; the file says when there were more

interface List { name: "recent" | "this-month" | "last-month" | "evals" | "paired"; ttl: number; download: boolean }
export const LISTS: List[] = [
  { name: "recent", ttl: 10, download: false },
  { name: "this-month", ttl: 3600, download: true },
  { name: "last-month", ttl: 86400, download: true },
  { name: "evals", ttl: 10, download: false }, // the latest eval runs people shared; no month files
  { name: "paired", ttl: 10, download: false }, // the latest paired runs people shared, with the ratios worked out here
];
const isMonth = (list: List) => list.name === "this-month" || list.name === "last-month";

interface State { claimed_at: number; build: number; parts: number; period: string }

// the first day of the month `back` months ago, as "YYYY-MM-DD" (UTC, like date('now') in SQLite)
export const monthStart = (now: Date, back: number) =>
  new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() - back, 1)).toISOString().slice(0, 10);

const periodOf = (list: List, now: Date) =>
  isMonth(list) ? monthStart(now, list.name === "this-month" ? 0 : 1).slice(0, 7) : "";

// the database writes each row as JSON itself, so no record is parsed here
const ROW = "json_object('id', id, 'day', received_day, 'record', json(json_remove(payload, '$.public'))) as row";

// an eval run as JSON, written by the database like the others
const EVAL_ROW = "json_object('id', id, 'day', received_day, 'record', json_object('nature', nature, 'model', model, "
  + "'changed_roles', json(changed_roles), 'passed', case when passed is null then null else passed = 1 end, "
  + "'tokens', json_object('new_input', new_input, 'output', output, 'cache_write', cache_write, 'cache_read', cache_read), "
  + "'plan_steps', plan_steps, 'steps_not_needed', steps_not_needed)) as row";

// a paired run as JSON. The ratios are worked out here, from the stored numbers: harness over naked, so under 1 means the harness
// used less. Tokens count what was new or written, not cache reads, as the app's predictions do. Null when the naked arm had none.
const side = (p: string) => `json_object('tokens', json_object('new_input', ${p}_new_input, 'output', ${p}_output, `
  + `'cache_write', ${p}_cache_write, 'cache_read', ${p}_cache_read), 'cost_usd', ${p}_cost, 'seconds', ${p}_seconds, `
  + `'turns', ${p}_turns, 'tool_calls', ${p}_tool_calls, 'files_changed', ${p}_files, 'lines_added', ${p}_added, `
  + `'lines_removed', ${p}_removed, 'tests_passed', case when ${p}_tests is null then null else ${p}_tests = 1 end, `
  + `'render_ok', case when ${p}_render is null then null else ${p}_render = 1 end, `
  + `'qa_passed', case when ${p}_qa is null then null else ${p}_qa = 1 end, 'capped', ${p}_capped = 1, `
  + `'gave_up', ${p}_gave_up = 1, 'quality', ${p}_quality)`;
const counted = (p: string) => `(${p}_new_input + ${p}_output + ${p}_cache_write)`;
const PAIRED_ROW = "json_object('id', id, 'day', received_day, 'record', json_object('nature', nature, 'model', model, "
  + `'version', version, 'verdict', verdict, 'harness', ${side("h")}, 'naked', ${side("n")}, `
  + `'token_ratio', case when ${counted("n")} > 0 then round(1.0 * ${counted("h")} / ${counted("n")}, 4) end, `
  + "'cost_ratio', case when n_cost > 0 and h_cost is not null then round(h_cost / n_cost, 4) end)) as row";

async function pages(db: D1Database, list: List, now: Date): Promise<{ parts: string[]; more: boolean }> {
  const month = isMonth(list);
  const back = list.name === "last-month" ? 1 : 0;
  const size = month ? PER_PART : LATEST;
  const parts: string[] = [];
  let before = Number.MAX_SAFE_INTEGER;
  for (let part = 0; part < (month ? MAX_PARTS : 1); part++) {
    const query = db.prepare(
      list.name === "evals" ? `select id, ${EVAL_ROW} from eval_run where id < ? order by id desc limit ?`
      : list.name === "paired" ? `select id, ${PAIRED_ROW} from paired_run where id < ? order by id desc limit ?`
      : `select id, ${ROW} from telemetry where public = 1 and id < ?`
      + (month ? " and received_day >= ? and received_day < ?" : "") + " order by id desc limit ?",
    );
    const bound = month
      ? query.bind(before, monthStart(now, back), monthStart(now, back - 1), size)
      : query.bind(before, size);
    const { results } = await bound.all<{ id: number; row: string }>();
    if (results.length) parts.push(results.map((r) => r.row).join(","));
    if (results.length < size) return { parts, more: false };
    before = results[results.length - 1].id;
  }
  return { parts, more: month };
}

/** The snapshot to serve, rebuilt first if this request is the one that finds it due. Null while the first is building. */
async function snapshot(db: D1Database, list: List, now: Date): Promise<State | null> {
  const at = Math.floor(now.getTime() / 1000);
  const period = periodOf(list, now);
  const read = () => db.prepare("select claimed_at, build, parts, period from snapshot where name = ?")
    .bind(list.name).first<State>();
  let state = await read();
  if (!state || state.claimed_at <= at - list.ttl || (state.build && state.period !== period)) {
    // one statement decides who rebuilds: of many requests arriving together, one gets a row back
    const won = await db.prepare(
      "insert into snapshot (name, claimed_at) values (?, ?) on conflict (name) do update set claimed_at = excluded.claimed_at "
      + "where claimed_at <= ? or (build > 0 and period <> ?) returning claimed_at",
    ).bind(list.name, at, at - list.ttl, period).first();
    if (won) {
      const { parts, more } = await pages(db, list, now);
      const build = Math.max(at, (state?.build ?? 0) + 1);
      for (const [part, body] of parts.entries()) {
        await db.prepare("insert or replace into snapshot_part (name, build, part, body) values (?, ?, ?, ?)")
          .bind(list.name, build, part, body).run();
      }
      // a negative count means there were more records than a download holds
      await db.prepare("update snapshot set build = ?, parts = ?, period = ? where name = ?")
        .bind(build, more ? -parts.length : parts.length, period, list.name).run();
      // the one before is kept for requests still reading it
      await db.prepare("delete from snapshot_part where name = ? and build not in (?, ?)")
        .bind(list.name, build, state?.build ?? 0).run();
      state = await read();
    }
  }
  return state && state.build && state.period === period ? state : null;
}

async function serve(c: Context<{ Bindings: DataEnv }>, list: List): Promise<Response> {
  const url = new URL(c.req.url);
  if (url.search) return c.json({ error: "this address takes no parameters" }, 400);
  const limiter = list.download ? c.env.DOWNLOADS : c.env.READS;
  const who = c.req.header("cf-connecting-ip") ?? "local";
  if (limiter && !(await limiter.limit({ key: who })).success) {
    return c.json({ error: "slow down" }, 429, { "retry-after": "60" });
  }
  const edge = (globalThis as { caches?: { default?: Cache } }).caches?.default;
  const key = new Request(url.origin + url.pathname);
  const held = await edge?.match(key);
  if (held) {
    return c.req.header("if-none-match") === held.headers.get("etag")
      ? new Response(null, { status: 304, headers: held.headers }) : held;
  }
  const state = await snapshot(c.env.DB, list, new Date());
  if (!state) return c.json({ error: "being prepared, try again shortly" }, 503, { "retry-after": "5" });
  const etag = `"${list.name}-${state.build}"`;
  const headers = new Headers({
    "content-type": "application/json; charset=utf-8",
    "cache-control": `public, max-age=${Math.min(list.ttl, 3600)}`,
    "x-content-type-options": "nosniff",
    etag,
  });
  if (list.download) headers.set("content-disposition", `attachment; filename="pokepod-metrics-${state.period}.json"`);
  if (c.req.header("if-none-match") === etag) return new Response(null, { status: 304, headers });

  const total = Math.abs(state.parts);
  const text = new TextEncoder();
  let part = 0;
  // one part at a time, so a large month is never held in memory
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      const head = { month: state.period || null, built_at: state.build, truncated: state.parts < 0 };
      controller.enqueue(text.encode(JSON.stringify(head).slice(0, -1) + ',"records":['));
    },
    async pull(controller) {
      if (part >= total) {
        controller.enqueue(text.encode("]}"));
        controller.close();
        return;
      }
      const row = await c.env.DB.prepare("select body from snapshot_part where name = ? and build = ? and part = ?")
        .bind(list.name, state.build, part).first<{ body: string }>();
      if (!row) throw new Error("the snapshot changed while it was read");
      controller.enqueue(text.encode((part ? "," : "") + row.body));
      part += 1;
    },
  });
  const response = new Response(body, { headers });
  if (edge) c.executionCtx.waitUntil(edge.put(key, response.clone()));
  return response;
}

export function mountData(app: Hono<{ Bindings: DataEnv }>): void {
  for (const list of LISTS) app.get(`/v1/data/${list.name}`, (c) => serve(c, list));
}
