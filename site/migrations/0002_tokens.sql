-- A record is taken only with a token the server handed out. Only a fingerprint of it and the day it was issued are kept,
-- it works once, and it is not stored with the record: it cannot tie records to each other or to anyone.
create table telemetry_token (
    hash       text primary key,
    issued_day text not null
);
create index telemetry_token_by_day on telemetry_token (issued_day);

-- how many tokens were handed out each day, to cap what a flood can write
create table token_day (
    day    text primary key,
    issued integer not null
);
