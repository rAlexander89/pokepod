-- A record whose sender chose to have it listed is marked. Everything stored before this stays private.
alter table telemetry add column public integer not null default 0;
create index telemetry_public on telemetry (public, id);
create index telemetry_public_day on telemetry (public, received_day, id);

-- What visitors are served. Each list is built at most once per its time limit, however many people ask, so traffic cannot
-- run up database reads.
create table snapshot (
    name       text primary key,
    claimed_at integer not null,            -- when a rebuild was last started
    build      integer not null default 0,  -- the finished one to serve; 0 until there is one
    parts      integer not null default 0,
    period     text not null default ''     -- the month it covers
);
create table snapshot_part (
    name  text not null,
    build integer not null,
    part  integer not null,
    body  text not null,
    primary key (name, build, part)
);

-- For reading by hand: one row per agent per record, and one per kind of work per record. The column names say who each
-- number came from.
create view telemetry_agents as
select t.id, t.received_day, t.outcome,
       json_extract(a.value, '$.agent') as agent,
       json_extract(a.value, '$.runs') as runs,
       json_extract(a.value, '$.tokens') as tokens
from telemetry t, json_each(t.payload, '$.work.agents') a;

create view telemetry_steps as
select t.id, t.received_day, t.outcome,
       json_extract(t.payload, '$.work.plan_by') as plan_by,
       json_extract(k.value, '$.kind') as kind,
       json_extract(k.value, '$.planner_planned') as planner_planned,
       json_extract(k.value, '$.dev_done') as dev_done,
       json_extract(k.value, '$.dev_changed') as dev_changed,
       json_extract(k.value, '$.dev_not_needed') as dev_not_needed,
       json_extract(k.value, '$.dev_added') as dev_added,
       json_extract(k.value, '$.review_not_needed') as review_not_needed
from telemetry t, json_each(t.payload, '$.work.kinds') k;
