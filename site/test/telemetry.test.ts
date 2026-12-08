import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import * as entry from "../worker/index.ts";
import { DAILY_CAP, INSTANCE_CAP, TOKEN_CAP, TOKENS_PER_INSTANCE } from "../worker/payload.ts";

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

const json = { "content-type": "application/json" };

const register = async (env: object): Promise<string> =>
  ((await (await post(env, "/v1/telemetry/instance", json, "{}")).json()) as { instance: string }).instance;

const ask = (env: object, instance: string) =>
  post(env, "/v1/telemetry/token", { ...json, ...(instance ? { "x-pokepod-instance": instance } : {}) }, "{}");

// a registered copy with a token in hand
const holder = async (env: object) => {
  const instance = await register(env);
  const token = ((await (await ask(env, instance)).json()) as { token: string }).token;
  return { instance, token };
};

// a post as the app makes it: from a registered copy with a fresh token, unless others are given ("" for none)
const send = async (env: object, body: unknown, type = "application/json", given?: { instance: string; token: string }) => {
  const held = given ?? (await holder({ DB: (env as { DB: unknown }).DB }));
  const headers = { "content-type": type, ...(held.token ? { "x-pokepod-token": held.token } : {}),
    ...(held.instance ? { "x-pokepod-instance": held.instance } : {}) };
  return post(env, "/v1/telemetry", headers, typeof body === "string" ? body : JSON.stringify(body));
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

test("a record needs a token handed to the same copy, and a token works once", async () => {
  const db = database();
  const mine = await holder(db);
  const other = await holder(db);
  for (const given of [
    { instance: mine.instance, token: "" }, { instance: mine.instance, token: "made-up" },
    { instance: "", token: mine.token }, { instance: "made-up", token: mine.token },
    { instance: other.instance, token: mine.token },
  ]) assert.equal((await send(db, sample.payload, "application/json", given)).status, 400, JSON.stringify(given));
  assert.equal((await send(db, sample.payload, "application/json", mine)).status, 204);
  assert.equal((await send(db, sample.replaced, "application/json", mine)).status, 400);
  assert.equal(db.rows().length, 1);
});

test("only a registered copy gets tokens, only so many a day, and none once blocked", async () => {
  const db = database();
  assert.equal((await ask(db, "")).status, 400);
  assert.equal((await ask(db, "made-up")).status, 400);
  const mine = await holder(db);
  db.sqlite.prepare("update instance set issued = ?").run(TOKENS_PER_INSTANCE);
  assert.equal((await ask(db, mine.instance)).status, 429);
  db.sqlite.prepare("update instance set issued = 0, blocked = 1").run();
  assert.equal((await ask(db, mine.instance)).status, 400);
  assert.equal((await send(db, sample.payload, "application/json", mine)).status, 400);
});

test("requests that are not from a registered copy do not use up the day", async () => {
  const db = database(DAILY_CAP - 1);
  for (let i = 0; i < 3; i += 1) {
    await send(db, sample.payload, "application/json", { instance: "made-up", token: "made-up" });
    await ask(db, "made-up");
  }
  assert.equal(db.sqlite.prepare("select count(*) as n from token_day").get()?.n, 0);
  assert.equal((await send(db, sample.payload)).status, 204);
});

test("only fingerprints are kept, and no record says which copy sent it", async () => {
  const db = database();
  const mine = await holder(db);
  assert.notEqual(db.sqlite.prepare("select hash from instance").get()?.hash, mine.instance);
  assert.notEqual(db.sqlite.prepare("select hash from telemetry_token").get()?.hash, mine.token);
  await send(db, sample.payload, "application/json", mine);
  const columns = Object.keys(db.rows()[0] as object).join();
  assert.ok(!columns.includes("instance") && !columns.includes("token_hash"));
});

test("only so many ids and tokens are handed out in a day, and within the rate limit", async () => {
  const db = database();
  const mine = await holder(db);
  db.sqlite.prepare("update token_day set issued = ?").run(TOKEN_CAP);
  assert.equal((await ask(db, mine.instance)).status, 429);
  db.sqlite.prepare("update instance_day set issued = ?").run(INSTANCE_CAP);
  assert.equal((await post(db, "/v1/telemetry/instance", json, "{}")).status, 429);
  const limited = { ...database(), LIMITER: { limit: async () => ({ success: false }) } };
  assert.equal((await post(limited, "/v1/telemetry/instance", json, "{}")).status, 429);
});

test("turning sharing off ends that id and its tokens, and says nothing about which ids exist", async () => {
  const db = database();
  const mine = await holder(db);
  const other = await holder(db);
  const off = (instance: string) => post(db, "/v1/telemetry/instance/off", { ...json, "x-pokepod-instance": instance }, "{}");
  assert.equal((await off(mine.instance)).status, 204);
  assert.equal((await off("made-up")).status, 204);
  assert.equal((await send(db, sample.payload, "application/json", mine)).status, 400);
  assert.equal((await ask(db, mine.instance)).status, 400);
  assert.equal((await send(db, sample.payload, "application/json", other)).status, 204);
});

test("the entry file exports only the app: the Workers runtime refuses to start otherwise", () => {
  assert.deepEqual(Object.keys(entry), ["default"]);
});
