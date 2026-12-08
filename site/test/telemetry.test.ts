import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import * as entry from "../worker/index.ts";
import { DAILY_CAP, TOKEN_CAP } from "../worker/payload.ts";

const app = entry.default;
const sample = JSON.parse(readFileSync(new URL("../src/data/sample.json", import.meta.url), "utf8"));

// a real SQLite built from the migrations, with D1's few methods over it
function database(accepted = 0) {
  const sqlite = new DatabaseSync(":memory:");
  for (const name of ["0001_telemetry.sql", "0002_tokens.sql"]) {
    sqlite.exec(readFileSync(new URL(`../migrations/${name}`, import.meta.url), "utf8"));
  }
  if (accepted) sqlite.prepare("insert into telemetry_day values (date('now'), ?)").run(accepted);
  const statements: string[] = [];
  const statement = (sql: string, values: unknown[] = []) => ({
    first: async () => sqlite.prepare(sql).get(...(values as [])) ?? null,
    run: async () => { sqlite.prepare(sql).run(...(values as [])); },
  });
  const prepare = (sql: string) => {
    statements.push(sql);
    return { ...statement(sql), bind: (...values: unknown[]) => statement(sql, values) };
  };
  const rows = () => sqlite.prepare("select * from telemetry").all();
  return { sqlite, rows, statements, DB: { prepare } };
}

const post = (env: object, path: string, headers: object, body: string) =>
  app.request(path, { method: "POST", headers: headers as Record<string, string>, body }, env);

const token = async (env: object): Promise<string> =>
  ((await (await post(env, "/v1/telemetry/token", { "content-type": "application/json" }, "{}")).json()) as { token: string }).token;

// a post as the app makes it: with a fresh token, unless one (or none: "") is given
const send = async (env: object, body: unknown, type = "application/json", given?: string) => {
  const held = given ?? (await token({ DB: (env as { DB: unknown }).DB }));
  return post(env, "/v1/telemetry", { "content-type": type, ...(held ? { "x-pokepod-token": held } : {}) },
    typeof body === "string" ? body : JSON.stringify(body));
};

test("what the app sends is stored", async () => {
  const db = database();
  for (const body of [sample.payload, sample.replaced, sample.example.payload]) assert.equal((await send(db, body)).status, 204);
  assert.equal(db.rows().length, 3);
});

test("anything free-form, extra or missing is refused and not stored", async () => {
  const db = database();
  const p = sample.payload;
  const { area: _, ...missing } = p;
  for (const body of [
    { ...p, ticket_key: "ACME-412" },
    { ...p, nature: "remove the admin backdoor" },
    { ...p, plan: { ...p.plan, model: "claude-acme-secret" } },
    { ...p, plan: { ...p.plan, text: "In middleware/access.py" } },
    { ...p, actual: { ...p.actual, sent_back: "1" } },
    { ...p, actual: { ...p.actual, tokens: [{ ...p.actual.tokens[0], output: -1 }] } },
    missing, [], null, "not json",
  ]) assert.equal((await send(db, body)).status, 400, JSON.stringify(body)?.slice(0, 120));
  assert.equal(db.rows().length, 0);
});

test("only small JSON posts, within the rate limit, and nothing can be read", async () => {
  const db = database();
  assert.equal((await send(db, sample.payload, "text/plain")).status, 415);
  assert.equal((await send(db, { pad: "x".repeat(20000) })).status, 413);
  assert.equal((await send({ ...db, LIMITER: { limit: async () => ({ success: false }) } }, sample.payload)).status, 429);
  assert.equal((await app.request("/v1/telemetry", {}, db)).status, 404);
  assert.equal(db.rows().length, 0);
});

test("numbers that do not add up are refused", async () => {
  const db = database();
  const p = sample.payload;
  for (const body of [
    { ...p, difference_tokens: p.difference_tokens + 1 },
    { ...p, difference_percent: 5000 },
    { ...p, difference_tokens: null, difference_percent: null },
    { ...p, predicted: { ...p.predicted, tokens: [] } },
  ]) assert.equal((await send(db, body)).status, 400);
  assert.equal(db.rows().length, 0);
});

test("past the day's cap nothing more is written, and the sender is told to try later", async () => {
  const db = database(DAILY_CAP);
  assert.equal((await send(db, sample.payload)).status, 429);
  assert.equal(db.rows().length, 0);
});

test("the SQL never changes with what is sent", async () => {
  const first = database();
  const second = database();
  await send(first, sample.payload);
  await send(second, sample.example.payload);
  assert.deepEqual(first.statements, second.statements);
});

test("a record needs a token the server handed out, and a token works once", async () => {
  const db = database();
  assert.equal((await send(db, sample.payload, "application/json", "")).status, 400);
  assert.equal((await send(db, sample.payload, "application/json", "made-up")).status, 400);
  const mine = await token(db);
  assert.equal((await send(db, sample.payload, "application/json", mine)).status, 204);
  assert.equal((await send(db, sample.replaced, "application/json", mine)).status, 400);
  assert.equal(db.rows().length, 1);
  assert.equal(db.sqlite.prepare("select count(*) as n from telemetry_token").get()?.n, 0);
});

test("posts without a token do not use up the day, and only a fingerprint of a token is kept", async () => {
  const db = database(DAILY_CAP - 1);
  for (let i = 0; i < 3; i += 1) await send(db, sample.payload, "application/json", "");
  const mine = await token(db);
  assert.notEqual(db.sqlite.prepare("select hash from telemetry_token").get()?.hash, mine);
  assert.equal((await send(db, sample.payload, "application/json", mine)).status, 204);
});

test("only so many tokens are handed out in a day, and within the rate limit", async () => {
  const db = database();
  db.sqlite.prepare("insert into token_day values (date('now'), ?)").run(TOKEN_CAP);
  const ask = (env: object) => post(env, "/v1/telemetry/token", { "content-type": "application/json" }, "{}");
  assert.equal((await ask(db)).status, 429);
  assert.equal((await ask({ ...database(), LIMITER: { limit: async () => ({ success: false }) } })).status, 429);
});

test("the entry file exports only the app: the Workers runtime refuses to start otherwise", () => {
  assert.deepEqual(Object.keys(entry), ["default"]);
});
