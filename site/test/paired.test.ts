import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import app from "../worker/index.ts";
import { PAIRED_BATCH, PAIRED_DAILY_CAP } from "../worker/payload.ts";

function database() {
  const sqlite = new DatabaseSync(":memory:");
  for (const name of ["0001_telemetry.sql", "0002_tokens.sql", "0003_public.sql", "0004_evals.sql", "0005_paired.sql"]) {
    sqlite.exec(readFileSync(new URL(`../migrations/${name}`, import.meta.url), "utf8"));
  }
  const statement = (sql: string, values: unknown[] = []) => ({
    first: async () => sqlite.prepare(sql).get(...(values as [])) ?? null,
    run: async () => { sqlite.prepare(sql).run(...(values as [])); },
    all: async () => ({ results: sqlite.prepare(sql).all(...(values as [])) }),
  });
  const prepare = (sql: string) => ({ ...statement(sql), bind: (...values: unknown[]) => statement(sql, values) });
  const batch = async (list: { run(): Promise<void> }[]) => { for (const s of list) await s.run(); };
  return { sqlite, DB: { prepare, batch } };
}

const sample = JSON.parse(readFileSync(new URL("../src/data/sample.json", import.meta.url), "utf8"));
const json = { "content-type": "application/json" };
const post = (env: object, path: string, headers: object, body: string) =>
  app.request(path, { method: "POST", headers: headers as Record<string, string>, body }, env);
const holder = async (env: object) => {
  const instance = ((await (await post(env, "/v1/telemetry/instance", json, "{}")).json()) as { instance: string }).instance;
  const res = await post(env, "/v1/telemetry/token", { ...json, "x-pokepod-instance": instance }, "{}");
  return { instance, token: ((await res.json()) as { token: string }).token };
};
const send = async (env: object, body: unknown, given?: { instance: string; token: string }) => {
  const held = given ?? (await holder(env));
  return post(env, "/v1/telemetry/paired",
    { ...json, "x-pokepod-token": held.token, "x-pokepod-instance": held.instance }, JSON.stringify(body));
};


const arm = (over: object = {}) => ({
  tokens: { new_input: 100, output: 20, cache_write: 5, cache_read: 4000 }, cost_usd: 0.5, seconds: 120.5, turns: 10, tool_calls: 20,
  files_changed: 2, lines_added: 30, lines_removed: 4, tests_passed: true, render_ok: null, qa_passed: true, capped: false,
  gave_up: false, quality: 4, ...over,
});
const run = (over: object = {}) => ({
  nature: "bug_fix", model: "claude-sonnet-5-5", version: "0.0.1", verdict: "harness",
  harness: arm(), naked: arm({ tokens: { new_input: 200, output: 40, cache_write: 10, cache_read: 8000 }, cost_usd: 1, quality: 3 }), ...over,
});
const batch = (runs = [run()]) => ({ schema: 1, runs });
const rows = (db: ReturnType<typeof database>) => db.sqlite.prepare("select * from paired_run").all();

test("paired runs are stored, one row per run", async () => {
  const db = database();
  assert.equal((await send(db, batch([run(), run({ verdict: null })]))).status, 204);
  const stored = rows(db);
  assert.equal(stored.length, 2);
  assert.equal(stored[0].h_output, 20);
  assert.equal(stored[0].n_cost, 1);
  assert.equal(stored[0].h_render, null);
  assert.equal(stored[1].verdict, null);
});

test("anything free-form, extra or out of range is refused and nothing is stored", async () => {
  const db = database();
  for (const body of [
    batch([run({ title: "Fix the admin backdoor" })]),
    batch([run({ summary: "I changed login.py" })]),
    batch([run({ verdict: "the harness was great" })]),
    batch([run({ nature: "fix the admin backdoor" })]),
    batch([run({ model: "my-private-model" })]),
    batch([run({ version: "1.2.3-secret" })]),
    batch([run({ harness: arm({ file_names: ["login.py"] }) })]),
    batch([run({ harness: arm({ tokens: { new_input: -1, output: 0, cache_write: 0, cache_read: 0 } }) })]),
    batch([run({ harness: arm({ cost_usd: -1 }) })]),
    batch([run({ harness: arm({ cost_usd: 1e9 }) })]),
    batch([run({ harness: arm({ seconds: "fast" }) })]),
    batch([run({ harness: arm({ quality: 6 }) })]),
    batch([run({ harness: arm({ quality: 0 }) })]),
    batch([run({ harness: arm({ quality: 3.5 }) })]),
    batch([run({ naked: arm({ tests_passed: "yes" }) })]),
    batch([run({ naked: arm({ turns: 1.5 }) })]),
    batch([run({ naked: undefined })]),
    batch([]),
    batch(Array.from({ length: PAIRED_BATCH + 1 }, () => run())),
    { schema: 2, runs: [run()] }, { ...batch(), extra: 1 }, [], null,
  ]) assert.equal((await send(db, body)).status, 400, JSON.stringify(body)?.slice(0, 100));
  assert.equal(rows(db).length, 0);
});

test("a post needs a token handed to the same copy, and a token works once", async () => {
  const db = database();
  const held = await holder(db);
  assert.equal((await send(db, batch(), { ...held, token: "made up" })).status, 400);
  assert.equal((await send(db, batch(), held)).status, 204);
  assert.equal((await send(db, batch(), held)).status, 400);
  assert.equal(rows(db).length, 1);
});

test("each run counts against the day, and past the cap nothing more is written", async () => {
  const db = database();
  db.sqlite.prepare("insert into paired_day values (date('now'), ?)").run(PAIRED_DAILY_CAP - 1);
  assert.equal((await send(db, batch([run(), run()]))).status, 429);
  assert.equal(rows(db).length, 0);
});

test("a post without a token does not use the day up", async () => {
  const db = database();
  assert.equal((await post(db, "/v1/telemetry/paired", json, JSON.stringify(batch()))).status, 400);
  assert.equal(db.sqlite.prepare("select count(*) as n from paired_day").get()?.n, 0);
});

test("only small JSON posts", async () => {
  const db = database();
  const held = await holder(db);
  const headers = { "x-pokepod-token": held.token, "x-pokepod-instance": held.instance };
  assert.equal((await post(db, "/v1/telemetry/paired", { ...headers, "content-type": "text/plain" }, "{}")).status, 415);
  assert.equal((await post(db, "/v1/telemetry/paired", { ...json, ...headers }, "x".repeat(30 * 1024))).status, 413);
});

test("the list shows the latest runs with the ratios worked out here", async () => {
  const db = database();
  await send(db, batch([run({ nature: "ui" })]));
  await send(db, batch([run({ nature: "docs", verdict: "equal" })]));
  const res = await app.request("/v1/data/paired", {}, db);
  assert.equal(res.status, 200);
  const body = (await res.json()) as { records: { record: Record<string, unknown> & { harness: { tests_passed: number } } }[] };
  assert.deepEqual(body.records.map((r) => r.record.nature), ["docs", "ui"]);
  assert.equal(body.records[0].record.token_ratio, 0.5); // 125 against 250
  assert.equal(body.records[0].record.cost_ratio, 0.5);
  assert.equal(body.records[0].record.harness.tests_passed, 1); // SQLite writes a true as 1, as the eval list does
  assert.deepEqual(Object.keys(body.records[0].record).sort(),
    ["cost_ratio", "harness", "model", "naked", "nature", "token_ratio", "verdict", "version"]);
  assert.equal((await app.request("/v1/data/paired?x=1", {}, db)).status, 400);
});

test("the example on the privacy page is a record the server accepts", async () => {
  const db = database();
  assert.equal((await send(db, sample.paired)).status, 204);
});
