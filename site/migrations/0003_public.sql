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
