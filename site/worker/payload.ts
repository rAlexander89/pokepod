// What the server accepts, field for field what `telemetry_payload` builds in
// src/pokepod/domain/execution/prediction.py. Anything extra, missing or free-form is refused, so nothing a client
// sends can put a ticket's words, code or names into the database.

const NATURES = ["bug_fix", "security_fix", "feature", "new_endpoint", "endpoint_refactor", "refactor",
  "data_transform", "data_migration", "ui", "performance", "infrastructure", "tests", "docs", "other"];
const AREAS = ["router", "middleware", "api", "auth", "business_logic", "data_model", "database", "ui", "integration",
  "build", "infrastructure", "tooling", "other"];
const OUTCOMES = ["merged", "closed", "abandoned", "replaced"];
const KINDS = ["new_input", "output", "cache_write", "cache_read"];
// published model names only; the pattern lets a newer one through without a server change
const MODEL = /^(other|claude-(fable|opus|sonnet|haiku)-\d{1,2}(-\d{1,2})?)$/;
// planned against done, as `worklog.public` in src/pokepod/domain/delivery/worklog.py builds it
const WORK_KINDS = ["infra", "api", "data", "logic", "helpers", "ui", "state", "tests", "docs", "investigation"];
const VERDICTS = ["right_sized", "too_big", "too_small", "shortcut"];
const QA_VERDICTS = ["useful", "too_big", "missed_something", "none"];
// each count is named for who it came from
const COUNTS = ["planner_planned", "dev_done", "dev_changed", "dev_not_needed", "dev_added", "review_not_needed"];
const PLANNERS = ["intake", "product", "staff"];
const AGENTS = ["intake", "product", "staff", "estimator", "dev", "pr_review", "perf_review", "performance",
  "qa_planner", "qa", "pr_agent", "work_review", "triage"];
const MAX_TOKENS = 1e10;
// Far above what real use would send for a long while. Past it, senders are told to try later, so nothing real is lost.
export const DAILY_CAP = 5000;
export const EVAL_DAILY_CAP = 20000; // eval runs taken in a day
export const EVAL_BATCH = 100; // runs in one post
export const PAIRED_DAILY_CAP = 2000; // paired runs taken in a day
export const PAIRED_BATCH = 20; // paired runs in one post
export const TOKEN_CAP = 20000; // tokens handed out in a day
export const INSTANCE_CAP = 1000; // new ids in a day
export const TOKENS_PER_INSTANCE = 100; // tokens one copy may ask for in a day
export const TOKEN_DAYS = 90; // a ticket can take a long time to finish

export type Tokens = Record<string, string | number>;
export interface Payload {
  schema: 1 | 2;
  public?: boolean; // schema 2 only: the sender chose to have it listed
  work?: unknown;
  plan: { model: string; tokens: Tokens[]; version: number; length_characters: number };
  nature: string;
  area: string;
  outcome: string;
  predicted: { dev_model: string; tokens: Tokens[] };
  actual: { dev_model: string; tokens: Tokens[]; model_switches: number; sent_back: number; unmeasured_runs: number };
  difference_tokens: number | null;
  difference_percent: number | null;
}

type Check = (value: unknown) => boolean;

const whole = (max: number): Check => (v) => Number.isInteger(v) && (v as number) >= 0 && (v as number) <= max;
const oneOf = (words: string[]): Check => (v) => typeof v === "string" && words.includes(v);
const model: Check = (v) => typeof v === "string" && MODEL.test(v);
const orNull = (check: Check): Check => (v) => v === null || check(v);
const signed = (max: number): Check => (v) => Number.isInteger(v) && Math.abs(v as number) <= max;
const finite: Check = (v) => typeof v === "number" && Number.isFinite(v) && Math.abs(v) <= 1e12;

/** An object with exactly these keys, each passing its check. */
const exactly = (shape: Record<string, Check>): Check => (v) => {
  if (typeof v !== "object" || v === null || Array.isArray(v)) return false;
  const keys = Object.keys(v);
  return keys.length === Object.keys(shape).length
    && Object.entries(shape).every(([k, check]) => Object.hasOwn(v, k) && check((v as Record<string, unknown>)[k]));
};

const tokenRow = exactly({ model, ...Object.fromEntries(KINDS.map((k) => [k, whole(MAX_TOKENS)])) });
const tokenRows: Check = (v) => Array.isArray(v) && v.length <= 8 && v.every(tokenRow);

const workRow = exactly({ kind: oneOf(WORK_KINDS), ...Object.fromEntries(COUNTS.map((k) => [k, whole(1000)])) });
// a list with no word in it twice
const eachOnce = (key: string, max: number, row: Check): Check => (v) => Array.isArray(v) && v.length <= max
  && v.every(row) && new Set(v.map((r) => (r as Record<string, string>)[key])).size === v.length;
const agentRow = exactly({ agent: oneOf(AGENTS), runs: whole(1e5), tokens: whole(MAX_TOKENS) });
const work = exactly({
  plan_by: orNull(oneOf(PLANNERS)),
  kinds: eachOnce("kind", WORK_KINDS.length, workRow),
  review_verdict: orNull(oneOf(VERDICTS)),
  qa: exactly({ planner_checks: whole(1000), qa_passed: whole(1000), qa_failed: whole(1000), qa_not_run: whole(1000),
    review_verdict: oneOf(QA_VERDICTS) }),
  agents: eachOnce("agent", AGENTS.length, agentRow),
});

const first: Record<string, Check> = {
  schema: (v) => v === 1,
  plan: exactly({ model, tokens: tokenRows, version: whole(1000), length_characters: whole(1e6) }),
  nature: oneOf(NATURES),
  area: oneOf(AREAS),
  outcome: oneOf(OUTCOMES),
  predicted: exactly({ dev_model: model, tokens: tokenRows }),
  actual: exactly({ dev_model: model, tokens: tokenRows, model_switches: whole(1000), sent_back: whole(1000),
    unmeasured_runs: whole(1e5) }),
  difference_tokens: orNull(signed(MAX_TOKENS)),
  difference_percent: orNull(finite),
};
const payload = exactly(first);
const withWork = exactly({ ...first, schema: (v) => v === 2, public: (v) => typeof v === "boolean", work });

// what the over/under is counted in: cache reads are left out, as in the app
const counted = (rows: Tokens[]) =>
  rows.reduce((sum, r) => sum + Number(r.new_input) + Number(r.output) + Number(r.cache_write), 0);

/** The numbers have to agree with each other, which junk with the right shape usually does not. */
function addsUp(p: Payload): boolean {
  const predicted = counted(p.predicted.tokens);
  if (predicted <= 0) return false;
  if (p.outcome === "replaced") return p.difference_tokens === null && p.difference_percent === null;
  const difference = counted(p.actual.tokens) - predicted;
  return p.difference_tokens === difference && p.difference_percent !== null
    && Math.abs(p.difference_percent - (difference * 100) / predicted) <= 0.051;
}

export const isPayload = (value: unknown): value is Payload =>
  (payload(value) || withWork(value)) && addsUp(value as Payload);

// Eval results, as `evals.public` builds them. Names of variants, case text and prompt text have no place in it.
const ROLES = ["intake", "product", "staff", "dev", "qa_planner", "qa", "retro"];
const evalRun = exactly({
  nature: oneOf(NATURES),
  model,
  changed_roles: (v) => Array.isArray(v) && v.length <= ROLES.length && v.every(oneOf(ROLES)) && new Set(v).size === v.length,
  passed: (v) => v === null || typeof v === "boolean",
  tokens: exactly(Object.fromEntries(KINDS.map((k) => [k, whole(MAX_TOKENS)]))),
  plan_steps: whole(1000),
  steps_not_needed: whole(1000),
});
const evalBatch = exactly({
  schema: (v) => v === 3,
  runs: (v) => Array.isArray(v) && v.length >= 1 && v.length <= EVAL_BATCH && v.every(evalRun),
});

export interface EvalRun {
  nature: string; model: string; changed_roles: string[]; passed: boolean | null; tokens: Record<string, number>;
  plan_steps: number; steps_not_needed: number;
}
export const isEvalBatch = (value: unknown): value is { schema: 3; runs: EvalRun[] } =>
  evalBatch(value) && (value as { runs: EvalRun[] }).runs.every((r) => r.steps_not_needed <= r.plan_steps);

// Paired runs, as `paired.public` builds them: the Pokepod harness against plain Claude Code on one task. Numbers, booleans and words
// from fixed lists, and nothing else: no task text, title, key, diff, summary, reason, file name, repo or app name.
const VERSION = /^\d{1,3}\.\d{1,3}\.\d{1,3}$/;
const PAIRED_VERDICTS = ["harness", "naked", "equal"];
const flag: Check = (v) => typeof v === "boolean";
const amount = (max: number): Check => (v) => typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= max;
const score: Check = (v) => Number.isInteger(v) && (v as number) >= 1 && (v as number) <= 5;
const pairedArm = exactly({
  tokens: exactly(Object.fromEntries(KINDS.map((k) => [k, whole(MAX_TOKENS)]))),
  cost_usd: orNull(amount(10000)),
  seconds: amount(1e6),
  turns: whole(1e5),
  tool_calls: whole(1e6),
  files_changed: whole(1e5),
  lines_added: whole(1e8),
  lines_removed: whole(1e8),
  tests_passed: orNull(flag),
  render_ok: orNull(flag),
  qa_passed: orNull(flag),
  capped: flag,
  gave_up: flag,
  quality: orNull(score),
});
const pairedRun = exactly({
  nature: oneOf(NATURES),
  model,
  version: (v) => typeof v === "string" && VERSION.test(v),
  verdict: orNull(oneOf(PAIRED_VERDICTS)),
  harness: pairedArm,
  naked: pairedArm,
});
const pairedBatch = exactly({
  schema: (v) => v === 1,
  runs: (v) => Array.isArray(v) && v.length >= 1 && v.length <= PAIRED_BATCH && v.every(pairedRun),
});

export interface PairedArm {
  tokens: Record<string, number>; cost_usd: number | null; seconds: number; turns: number; tool_calls: number;
  files_changed: number; lines_added: number; lines_removed: number; tests_passed: boolean | null; render_ok: boolean | null;
  qa_passed: boolean | null; capped: boolean; gave_up: boolean; quality: number | null;
}
export interface PairedRun {
  nature: string; model: string; version: string; verdict: string | null; harness: PairedArm; naked: PairedArm;
}
export const isPairedBatch = (value: unknown): value is { schema: 1; runs: PairedRun[] } => pairedBatch(value);
