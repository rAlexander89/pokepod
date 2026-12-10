-- Paired runs that people chose to share: one task worked down two paths, the Pokepod harness (h_) and plain Claude Code (n_).
-- Numbers, booleans and words from fixed lists only: the app builds each record from `paired.public`
-- (src/pokepod/domain/execution/paired.py) and the Worker refuses anything else. There is no ticket text, title, key, diff, summary,
-- reason, file name, repo or app name here, and no column that could hold one. The ratios are worked out when the data is read.
create table paired_run (
    id             integer primary key autoincrement,
    received_day   text not null,
    nature         text not null,
    model          text not null,
    version        text not null,
    verdict        text,                 -- harness, naked, equal, or null when the person gave none
    h_new_input    integer not null, h_output integer not null, h_cache_write integer not null, h_cache_read integer not null,
    h_cost         real, h_seconds real not null, h_turns integer not null, h_tool_calls integer not null,
    h_files        integer not null, h_added integer not null, h_removed integer not null,
    h_tests        integer, h_render integer, h_qa integer,   -- 1, 0, or null when the check did not run
    h_capped       integer not null, h_gave_up integer not null, h_quality integer,
    n_new_input    integer not null, n_output integer not null, n_cache_write integer not null, n_cache_read integer not null,
    n_cost         real, n_seconds real not null, n_turns integer not null, n_tool_calls integer not null,
    n_files        integer not null, n_added integer not null, n_removed integer not null,
    n_tests        integer, n_render integer, n_qa integer,
    n_capped       integer not null, n_gave_up integer not null, n_quality integer
);
create index paired_run_day on paired_run (received_day, id);

-- how many paired runs were taken today, so a flood stops at a fixed size
create table paired_day (day text primary key, accepted integer not null default 0);
