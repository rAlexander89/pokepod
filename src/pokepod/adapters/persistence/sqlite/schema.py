"""The core schema: its numbered steps, the gate that refuses an out-of-date database, and `upgrade`."""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from pokepod import plugin_api as api
from pokepod.adapters.persistence.sqlite import agent_runs, changes, evals, fix_memory, lifecycle, migrations, outcomes, paired, pause, predictions, resolutions, runs, update_check, usage
from pokepod.adapters.persistence.sqlite.migrations import Namespace, NotCurrent, Step

SCHEMA = """
pragma foreign_keys = on;

create table if not exists project (
    key           text primary key,
    name          text not null,
    discovered_at integer not null
);

create table if not exists project_status (
    project_key text not null references project(key),
    name        text not null,
    category    text not null check (category in ('new', 'indeterminate', 'done')),
    source      text not null check (source in ('observed', 'workflow')),
    primary key (project_key, name)
);

create table if not exists stage_mapping (
    project_key text not null references project(key),
    stage       text not null,
    status_name text,
    reason      text not null,
    primary key (project_key, stage),
    foreign key (project_key, status_name) references project_status(project_key, name)
);

create table if not exists sprint (
    id            text primary key,
    board_id      text not null,
    name          text not null,
    state         text not null check (state in ('future', 'active', 'closed')),
    goal          text,
    start_date    integer,
    end_date      integer,
    complete_date integer,
    synced_at     integer not null
);
create index if not exists sprint_state on sprint (state);

create table if not exists sprint_event (
    id         integer primary key autoincrement,
    sprint_id  text not null references sprint(id),
    at         integer not null,
    from_state text,
    to_state   text not null,
    source     text not null check (source in ('sync', 'user'))
);

create table if not exists ticket (
    key                  text primary key,
    project_key          text not null references project(key),
    jira_id              text not null,
    summary              text not null,
    description          text,
    acceptance           text,
    issue_type           text,
    priority             text,
    points               real,
    assignee_id          text,
    jira_status          text not null,
    jira_status_category text,
    labels               text not null default '[]',
    sprint_id            text references sprint(id),
    stage                text,
    flags                text not null default '[]',
    jira_updated         integer,
    synced_at            integer not null,
    removed_at           integer
);
create index if not exists ticket_stage on ticket (stage);
create index if not exists ticket_project on ticket (project_key);
create index if not exists ticket_sprint_id on ticket (sprint_id);

create table if not exists ticket_event (
    id         integer primary key autoincrement,
    ticket_key text not null references ticket(key),
    at         integer not null,
    actor      text not null,
    kind       text not null,
    from_value text,
    to_value   text,
    detail     text
);
create index if not exists ticket_event_key on ticket_event (ticket_key, at);

create table if not exists ticket_comment (
    id              integer primary key autoincrement,
    ticket_key      text not null references ticket(key),
    origin          text not null check (origin in ('jira', 'user', 'agent')),
    jira_comment_id text unique,
    author          text not null,
    body            text not null,
    created_at      integer not null,
    updated_at      integer,
    synced_at       integer
);
create index if not exists ticket_comment_key on ticket_comment (ticket_key, created_at);

create table if not exists sync_run (
    id          integer primary key autoincrement,
    started_at  integer not null,
    finished_at integer,
    kind        text not null check (kind in ('active', 'past', 'backlog')),
    status      text not null check (status in ('running', 'ok', 'failed')),
    counts      text,
    error       text
);

-- Changes waiting to be pushed to Jira by the Jira agent. Each row is sent at most once.
create table if not exists outbox (
    id          integer primary key autoincrement,
    created_at  integer not null,
    ticket_key  text not null references ticket(key),
    kind        text not null check (kind in ('transition')),
    target_stage text not null,
    actor       text not null,
    status      text not null check (status in
                ('pending', 'sending', 'sent', 'skipped', 'blocked', 'conflict', 'failed', 'superseded')),
    attempts    integer not null default 0,
    detail      text,
    jira_response text,
    updated_at  integer
);
create index if not exists outbox_status on outbox (status);
create index if not exists outbox_ticket on outbox (ticket_key, status);

create view if not exists active_sprint_tickets as
select t.*, s.name as sprint_name
from ticket t
join sprint s on s.id = t.sprint_id
where s.state = 'active' and t.removed_at is null;

create view if not exists past_sprints as
select * from sprint where state = 'closed';

create view if not exists backlog_tickets as
select * from ticket where sprint_id is null and removed_at is null;
"""


LINK_SCHEMA = """
create table if not exists ticket_link (
    ticket_key    text not null,
    other_key     text not null,
    link_type     text not null,
    direction     text not null,
    other_summary text,
    other_status  text,
    primary key (ticket_key, other_key, link_type)
);
"""


def _ticket_columns(conn: sqlite3.Connection) -> list[str]:
    return [r[1] for r in conn.execute("pragma table_info(ticket)")]


def _step_1(conn: sqlite3.Connection) -> None:
    """The whole schema as it is today, every statement `if not exists`. A database from before the migration
    runner already has these tables, so running this on it changes nothing."""
    parts = [SCHEMA, LINK_SCHEMA, runs.SCHEMA, usage.SCHEMA, lifecycle.SCHEMA, changes.SCHEMA, pause.SCHEMA,
             agent_runs.SCHEMA]
    conn.executescript("\n".join(part.strip().rstrip(";") + ";" for part in parts))


def _step_2(conn: sqlite3.Connection) -> None:
    if "assignee_name" not in _ticket_columns(conn):
        conn.execute("alter table ticket add column assignee_name text")


def _step_3(conn: sqlite3.Connection) -> None:
    if "sort_order" not in _ticket_columns(conn):
        conn.execute("alter table ticket add column sort_order integer")


def _step_4(conn: sqlite3.Connection) -> None:
    """The needs_refinement stage was removed: its tickets and mapping rows move to in_refinement."""
    conn.execute("update ticket set stage = 'in_refinement' where stage = 'needs_refinement'")
    conn.execute("delete from stage_mapping where stage = 'needs_refinement'")


def _step_5(conn: sqlite3.Connection) -> None:
    """Links from Jira are synced already; new local links are not."""
    link_cols = [r[1] for r in conn.execute("pragma table_info(ticket_link)")]
    if "synced" not in link_cols:
        conn.execute("alter table ticket_link add column synced integer not null default 1")


# Tables whose rows belong to one workflow. Each gets a workflow_id that defaults to 'default'.
# The kind the default workflow was created from. It becomes the workflow plugin's name when that plugin is extracted.
DEFAULT_WORKFLOW_KIND = "kanban"
WORKFLOW_SCOPED = ("ticket", "sprint", "outbox", "runs", "agent_run", "llm_calls", "lifecycle")


def _step_6(conn: sqlite3.Connection) -> None:
    """Workflow scoping: a workflow table with the implicit 'default' workflow, and a workflow_id on each scoped
    table. Existing rows get 'default', so a single-workflow install sees no change.

    No foreign key: SQLite does not allow one on a column added with ALTER when its default is not NULL. The
    engine checks workflow ids in code instead. Primary keys stay as they are; a second workflow will need the
    ticket key to be unique per workflow, which is a later step.
    """
    default_id = api.DEFAULT_WORKFLOW_ID
    conn.execute(
        "create table if not exists workflow (id text primary key, kind text not null, "
        "settings text not null default '{}', created_at integer not null)")
    conn.execute("insert or ignore into workflow (id, kind, settings, created_at) values (?, ?, '{}', 0)",
                 (default_id, DEFAULT_WORKFLOW_KIND))
    for table in WORKFLOW_SCOPED:
        cols = [r[1] for r in conn.execute(f"pragma table_info({table})")]
        if "workflow_id" not in cols:
            conn.execute(f"alter table {table} add column workflow_id text not null default '{default_id}'")


def _step_7(conn: sqlite3.Connection) -> None:
    """Notices raised to the user: what kind, from which plugin or part of the engine, and the message."""
    conn.execute("""create table if not exists notification (
        id integer primary key autoincrement,
        created_at integer not null,
        kind text not null check (kind in ('error', 'warning', 'info')),
        source text not null,
        message text not null,
        acknowledged_at integer
    )""")


def _step_8(conn: sqlite3.Connection) -> None:
    """Notices can offer to retry an action, and can be of kind success. SQLite cannot change a check constraint, so
    the table is rebuilt with the new definition and its rows are kept."""
    cols = [r[1] for r in conn.execute("pragma table_info(notification)")]
    if "action" in cols and "success" in (conn.execute(
            "select sql from sqlite_master where type = 'table' and name = 'notification'").fetchone()[0] or ""):
        return
    conn.execute("""create table notification_new (
        id integer primary key autoincrement,
        created_at integer not null,
        kind text not null check (kind in ('error', 'warning', 'info', 'success')),
        source text not null,
        message text not null,
        acknowledged_at integer,
        action text not null default ''
    )""")
    old_cols = ", ".join(c for c in ("id", "created_at", "kind", "source", "message", "acknowledged_at") if c in cols)
    conn.execute(f"insert into notification_new ({old_cols}) select {old_cols} from notification")
    conn.execute("drop table notification")
    conn.execute("alter table notification_new rename to notification")


def _step_9(conn: sqlite3.Connection) -> None:
    """A notice can name the ticket and the stage an error came from."""
    cols = [r[1] for r in conn.execute("pragma table_info(notification)")]
    if "ticket" not in cols:
        conn.execute("alter table notification add column ticket text not null default ''")
    if "stage" not in cols:
        conn.execute("alter table notification add column stage text not null default ''")


def _step_10(conn: sqlite3.Connection) -> None:
    """The hotfix_review stage was removed (a hotfix is the Jira label now): its tickets and mapping rows move to in_refinement."""
    conn.execute("update ticket set stage = 'in_refinement' where stage = 'hotfix_review'")
    conn.execute("delete from stage_mapping where stage = 'hotfix_review'")


def _step_11(conn: sqlite3.Connection) -> None:
    """The org-side stages are gone. Tickets that were merged, in regression or performance, or deployed are done: the
    org merged them. The old mapping rows go; the next sync rebuilds them."""
    conn.execute("update ticket set stage = 'done' where stage in ('merged', 'regression', 'performance', 'deployed')")
    conn.execute("delete from stage_mapping where stage in ('merged', 'regression', 'performance', 'deployed')")


def _step_12(conn: sqlite3.Connection) -> None:
    """Token predictions."""
    for statement in predictions.SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)


def _step_13(conn: sqlite3.Connection) -> None:
    """A notice can say where it leads: a page of this app, and the words on the button."""
    cols = [r[1] for r in conn.execute("pragma table_info(notification)")]
    for name in ("href", "link_text"):
        if name not in cols:
            conn.execute(f"alter table notification add column {name} text not null default ''")


def _step_14(conn: sqlite3.Connection) -> None:
    """The server takes a record only with a token it handed out: kept here from the prediction until the send."""
    if "telemetry_token" not in [r[1] for r in conn.execute("pragma table_info(token_prediction)")]:
        conn.execute("alter table token_prediction add column telemetry_token text not null default ''")


def _step_15(conn: sqlite3.Connection) -> None:
    """Opening a notice marks it seen. Review alerts raised before notices had links are given one from their words."""
    if "seen_at" not in [r[1] for r in conn.execute("pragma table_info(notification)")]:
        conn.execute("alter table notification add column seen_at integer")
    rows = conn.execute("select id, message from notification where source = 'rAlexander89/pr-review' and href = ''").fetchall()
    for notice_id, message in (tuple(r) for r in rows):
        found = re.match(r"A review of ([\w.-]+/[\w.-]+)#(\d+) is ready", message)
        if found:
            conn.execute("update notification set href = ?, link_text = 'Open review' where id = ?",
                         (f"/pr-reviews/for?repo={found[1]}&number={found[2]}", notice_id))


def _step_16(conn: sqlite3.Connection) -> None:
    """Eval cases and the runs made on them."""
    for statement in evals.SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)


def _step_17(conn: sqlite3.Connection) -> None:
    """Fix memory: what a person did to unblock a flag, with a vector for finding it again."""
    for statement in fix_memory.SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)


def _step_18(conn: sqlite3.Connection) -> None:
    """The environment scout's notes, one for each app of a repo, in the fix memory's own tables."""
    for statement in fix_memory.SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)


def _step_19(conn: sqlite3.Connection) -> None:
    """What became of Dev's merged lines, and the overall outcome Dev reported on each eval run."""
    for statement in outcomes.SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
    if "report" not in [r[1] for r in conn.execute("pragma table_info(eval_result)")]:
        conn.execute("alter table eval_result add column report text not null default ''")


def _step_20(conn: sqlite3.Connection) -> None:
    """What was tried for each failed setup step or check, so the same fix is never offered twice."""
    for statement in resolutions.SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)


def _step_21(conn: sqlite3.Connection) -> None:
    """Paired runs: one task worked down two paths (the harness and plain Claude Code), and what each arm came to."""
    for statement in paired.SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)


def _step_22(conn: sqlite3.Connection) -> None:
    """The last look for a newer version of Pokepod, and which version was already announced."""
    for statement in update_check.SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)


CORE = Namespace("core", (
    Step(1, "initial schema", _step_1),
    Step(2, "ticket.assignee_name", _step_2),
    Step(3, "ticket.sort_order", _step_3),
    Step(4, "move needs_refinement to in_refinement", _step_4),
    Step(5, "ticket_link.synced", _step_5),
    Step(6, "workflow table and workflow_id on scoped tables", _step_6),
    Step(7, "notification table", _step_7),
    Step(8, "notification.action: what a notice can try again", _step_8),
    Step(9, "notification.ticket and notification.stage: where an error came from", _step_9),
    Step(10, "move hotfix_review to in_refinement", _step_10),
    Step(11, "merged, regression, performance and deployed tickets are done", _step_11),
    Step(12, "token_prediction table", _step_12),
    Step(13, "a notice can carry a link", _step_13),
    Step(14, "a prediction holds the token its record is shared with", _step_14),
    Step(15, "a notice can be seen, and old review alerts get their link", _step_15),
    Step(16, "eval cases and results", _step_16),
    Step(17, "fix memory", _step_17),
    Step(18, "app notes from the environment scout", _step_18),
    Step(19, "outcomes of Dev's merged lines, and Dev's report on eval runs", _step_19),
    Step(20, "what was tried for each failed setup step or check", _step_20),
    Step(21, "paired runs: the harness against plain Claude Code on one task", _step_21),
    Step(22, "the last look for a newer Pokepod", _step_22),
))


def namespaces(extra: tuple[Namespace, ...] = ()) -> tuple[Namespace, ...]:
    """Every namespace this code knows about, plus the enabled plugins' (`extra`). The LangGraph import is lazy."""
    from pokepod.adapters.workflow.langgraph import NAMESPACE as LANGGRAPH
    return (CORE, LANGGRAPH) + tuple(extra)


def require_current(path: Path, extra: tuple[Namespace, ...] = ()) -> None:
    """Refuse a missing, out-of-date, or newer database. Never creates or changes the file."""
    path = Path(path)
    if not path.exists():
        raise NotCurrent(f"no database at {path}. Run `pokepod upgrade` to create it.")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        waiting = migrations.plan(conn, namespaces(extra))
    finally:
        conn.close()
    if waiting:
        names = ", ".join(f"{ns.name} {step.version} ({step.name})" for ns, step in waiting)
        raise NotCurrent(f"{path} needs an upgrade: {names}. Run `pokepod upgrade`.", waiting)


@dataclass(frozen=True)
class UpgradeReport:
    path: Path
    steps: list          # (namespace name, version, step name) that ran, or would run on a dry run
    backup: Path | None


def upgrade(path: Path, *, dry_run: bool = False, clock=time.time, extra: tuple[Namespace, ...] = ()) -> UpgradeReport:
    """Back up the database, then run every waiting step. A dry run only reports what would run."""
    path = Path(path)
    exists = path.exists()
    conn = sqlite3.connect(str(path) if exists or not dry_run else ":memory:", isolation_level=None)
    try:
        waiting = migrations.plan(conn, namespaces(extra))
        listing = [(ns.name, step.version, step.name) for ns, step in waiting]
        if dry_run or not waiting:
            return UpgradeReport(path, listing, None)
        backup = None
        if exists:
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(clock()))
            backup = path.with_name(f"{path.name}.bak-{stamp}")
            target = sqlite3.connect(str(backup))
            try:
                conn.backup(target)
            finally:
                target.close()
        conn.execute("pragma foreign_keys = on")
        migrations.apply(conn, waiting, clock)
        return UpgradeReport(path, listing, backup)
    finally:
        conn.close()


def open_plugin_store(path: Path, identity: str) -> sqlite3.Connection:
    """A connection for one plugin. It reads and writes only tables named with the plugin's prefix; anything else is
    refused by the engine, not by the plugin's good behaviour."""
    from pokepod.adapters.persistence.sqlite.migrations import table_prefix, confine
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.set_authorizer(confine(table_prefix(identity)))
    return conn


def connect(path: Path) -> sqlite3.Connection:
    """Open a current database. Refuses one that needs an upgrade; never changes it."""
    require_current(path)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma foreign_keys = on")
    return conn
