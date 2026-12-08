-- Each copy of Pocket Pod that shares gets a random id the first time, and asks for tokens with it. A record is taken only
-- with a token handed to that same copy. Only fingerprints are kept, and neither is stored with a record, so records cannot
-- be tied to a copy or to each other.
create table instance (
    hash        text primary key,
    created_day text not null,
    day         text not null,              -- the last day it asked for a token
    issued      integer not null default 0, -- tokens it was given that day
    blocked     integer not null default 0, -- set by hand to shut a noisy one out
    off_day     text                        -- the day its person turned sharing off: it never works again
);

create table telemetry_token (
    hash       text primary key,
    instance   text not null,
    issued_day text not null
);
create index telemetry_token_by_day on telemetry_token (issued_day);

-- how many ids and tokens were handed out each day, to cap what a flood can write
create table instance_day (
    day    text primary key,
    issued integer not null
);
create table token_day (
    day    text primary key,
    issued integer not null
);
