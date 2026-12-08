import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import * as entry from "../worker/index.ts";
import { DAILY_CAP } from "../worker/payload.ts";

const app = entry.default;
const sample = JSON.parse(readFileSync(new URL("../src/data/sample.json", import.meta.url), "utf8"));

function database(accepted = 0) {
  const rows: unknown[][] = [];
  const statements: string[] = [];
  let today = accepted;
  const prepare = (sql: string) => {
    statements.push(sql);
    return { first: async () => ({ accepted: ++today }), bind: (...values: unknown[]) => ({ run: async () => { rows.push(values); } }) };
  };
  return { rows, statements, DB: { prepare } };
}

const send = (env: object, body: unknown, type = "application/json") =>
  app.request("/v1/telemetry", { method: "POST", headers: { "content-type": type },
    body: typeof body === "string" ? body : JSON.stringify(body) }, env);

test("what the app sends is stored", async () => {
  const db = database();
  for (const body of [sample.payload, sample.replaced, sample.example.payload]) assert.equal((await send(db, body)).status, 204);
  assert.equal(db.rows.length, 3);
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
  assert.equal(db.rows.length, 0);
});

test("only small JSON posts, within the rate limit, and nothing can be read", async () => {
  const db = database();
  assert.equal((await send(db, sample.payload, "text/plain")).status, 415);
  assert.equal((await send(db, { pad: "x".repeat(20000) })).status, 413);
  assert.equal((await send({ ...db, LIMITER: { limit: async () => ({ success: false }) } }, sample.payload)).status, 429);
  assert.equal((await app.request("/v1/telemetry", {}, db)).status, 404);
  assert.equal(db.rows.length, 0);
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
  assert.equal(db.rows.length, 0);
});

test("past the day's cap nothing more is written, and the sender is told to try later", async () => {
  const db = database(DAILY_CAP);
  assert.equal((await send(db, sample.payload)).status, 429);
  assert.equal(db.rows.length, 0);
});

test("the SQL never changes with what is sent", async () => {
  const first = database();
  const second = database();
  await send(first, sample.payload);
  await send(second, sample.example.payload);
  assert.deepEqual(first.statements, second.statements);
});

test("the entry file exports only the app: the Workers runtime refuses to start otherwise", () => {
  assert.deepEqual(Object.keys(entry), ["default"]);
});
