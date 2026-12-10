-- One row per record Pocket Pod sends. No address, user agent, account or install id, and only the day it arrived.
create table telemetry (
    id                  integer primary key autoincrement,
    received_day        text not null,
    schema_version      integer not null,
    nature              text not null,
    area                text not null,
    outcome             text not null,
    plan_model          text not null,
    plan_version        integer not null,
    plan_length         integer not null,
    predicted_dev_model text not null,
    actual_dev_model    text not null,
    model_switches      integer not null,
    sent_back           integer not null,
    unmeasured_runs     integer not null,
    difference_tokens   integer,
    difference_percent  real,
    payload             text not null
);
create index telemetry_by_kind on telemetry (nature, plan_model);
-- the same record sent again the same day is kept once
create unique index telemetry_once on telemetry (received_day, payload);

-- how many records were taken each day, to cap what a flood can write
create table telemetry_day (
    day      text primary key,
    accepted integer not null
);
