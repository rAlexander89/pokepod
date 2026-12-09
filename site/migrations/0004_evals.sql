-- Eval results that people chose to share, one row per run. Numbers and words from fixed lists only: the app builds each
-- record from `evals.public` (src/pokepod/domain/execution/evals.py) and the Worker refuses anything else. A sender who
-- shares evals has agreed to have them listed, so every row here can be read back.
create table eval_run (
    id               integer primary key autoincrement,
    received_day     text not null,
    nature           text not null,
    model            text not null,
    changed_roles    text not null,        -- JSON list of agent names whose prompt was changed
    passed           integer,              -- 1, 0, or null when nothing checked the run
    new_input        integer not null,
    output           integer not null,
    cache_write      integer not null,
    cache_read       integer not null,
    plan_steps       integer not null,
    steps_not_needed integer not null
);
create index eval_run_day on eval_run (received_day, id);

-- how many runs were taken today, so a flood stops at a fixed size
create table eval_day (day text primary key, accepted integer not null default 0);
