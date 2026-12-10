import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import app from "../worker/index.ts";
import { EVAL_BATCH, EVAL_DAILY_CAP } from "../worker/payload.ts";

function database() {
  const sqlite = new DatabaseSync(":memory:");
  for (const name of ["0001_telemetry.sql", "0002_tokens.sql", "0003_public.sql", "0004_evals.sql"]) {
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
  return post(env, "/v1/telemetry/evals",
    { ...json, "x-pokepod-token": held.token, "x-pokepod-instance": held.instance }, JSON.stringify(body));
};

const run = (over: object = {}) => ({
  nature: "bug_fix", model: "claude-sonnet-5-5", changed_roles: ["dev"], passed: true,
  tokens: { new_input: 100, output: 20, cache_write: 5, cache_read: 4000 }, plan_steps: 3, steps_not_needed: 1, ...over,
});
const batch = (runs = [run()]) => ({ schema: 3, runs });
const rows = (db: ReturnType<typeof database>) => db.sqlite.prepare("select * from eval_run").all();

test("eval results are stored, one row per run", async () => {
  const db = database();
  assert.equal((await send(db, batch([run(), run({ passed: null, changed_roles: [] })]))).status, 204);
  assert.equal(rows(db).length, 2);
});

test("anything free-form, extra or inconsistent is refused and nothing is stored", async () => {
  const db = database();
  for (const body of [
    batch([run({ variant: "my secret prompt idea" })]),
    batch([run({ nature: "fix the admin backdoor" })]),
    batch([run({ model: "my-private-model" })]),
    batch([run({ changed_roles: ["wizard"] })]),
    batch([run({ changed_roles: ["dev", "dev"] })]),
    batch([run({ tokens: { new_input: -1, output: 0, cache_write: 0, cache_read: 0 } })]),
    batch([run({ plan_steps: 1, steps_not_needed: 2 })]),
    batch([run({ passed: "yes" })]),
    batch([]),
    batch(Array.from({ length: EVAL_BATCH + 1 }, () => run())),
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
  const other = await holder(db);
  assert.equal((await send(db, batch(), { instance: other.instance, token: (await holder(db)).token })).status, 400);
  assert.equal(rows(db).length, 1);
});

test("each run counts against the day, and past the cap nothing more is written", async () => {
  const db = database();
  db.sqlite.prepare("insert into eval_day values (date('now'), ?)").run(EVAL_DAILY_CAP - 1);
  assert.equal((await send(db, batch([run(), run()]))).status, 429);
  assert.equal(rows(db).length, 0);
});

test("a post without a token does not use the day up", async () => {
  const db = database();
  const bad = await post(db, "/v1/telemetry/evals", json, JSON.stringify(batch()));
  assert.equal(bad.status, 400);
  assert.equal(db.sqlite.prepare("select count(*) as n from eval_day").get()?.n, 0);
});

test("only small JSON posts", async () => {
  const db = database();
  const held = await holder(db);
  const headers = { "x-pokepod-token": held.token, "x-pokepod-instance": held.instance };
  assert.equal((await post(db, "/v1/telemetry/evals", { ...headers, "content-type": "text/plain" }, "{}")).status, 415);
  assert.equal((await post(db, "/v1/telemetry/evals", { ...json, ...headers }, "x".repeat(60 * 1024))).status, 413);
});

test("the list shows the latest runs, newest first, as the app sent them", async () => {
  const db = database();
  await send(db, batch([run({ nature: "ui" })]));
  await send(db, batch([run({ nature: "docs", passed: false })]));
  const res = await app.request("/v1/data/evals", {}, db);
  assert.equal(res.status, 200);
  const body = (await res.json()) as { records: { record: ReturnType<typeof run> }[] };
  assert.deepEqual(body.records.map((r) => r.record.nature), ["docs", "ui"]);
  assert.equal(body.records[0].record.passed, 0);
  assert.deepEqual(Object.keys(body.records[0].record).sort(),
    ["changed_roles", "model", "nature", "passed", "plan_steps", "steps_not_needed", "tokens"]);
  assert.equal((await app.request("/v1/data/evals?x=1", {}, db)).status, 400);
});

test("the example on the privacy page is a record the server accepts", async () => {
  const db = database();
  assert.equal((await send(db, sample.evals)).status, 204);
});
