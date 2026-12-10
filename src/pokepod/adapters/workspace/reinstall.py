"""Reinstall on disk: find what Pokepod made, back it up, remove it, and bring the database back from zero.

Only paths this module lists are ever removed, and each is checked again at the moment of removal: it must sit inside a
folder Pokepod owns (the database folder, the config folder, the runs folder, the started-apps folder) and must not be,
hold or sit in one of the person's own repositories. Nothing here reads or prints a value from a file.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Callable

from pokepod.adapters.env import leftovers
from pokepod.domain.execution import leftovers as judging
from pokepod.domain.workspace import reinstall as plan_of
from pokepod.domain.workspace.reinstall import Found, Item, Plan, Tree

RUN_FOLDERS = ("runs", "scout", "evals", "jira-session", "jira-items", "envs", "browser-base", "home")
BACKUP_DIR = "reinstall-backups"
SERVING = ".pokepod-serving.json"
MEMORY_TABLES = ("fix_memory", "app_notes", "dev_change", "outcome_check")
ARCHIVE_NAMES = ("pokepod.sqlite", "workflow.json", "pokepod.lock", "MANIFEST.json")


# --- the server marker ------------------------------------------------------------------------------------------------

def mark_serving(db: Path, *, look=leftovers.look) -> None:
    """Write down that a Pokepod server started here (pid and start time), so a reinstall can refuse while it runs.
    Never raises: failing to write it must not stop the server."""
    try:
        mine = look(os.getpid())
        if mine is None:
            return
        (Path(db).parent / SERVING).write_text(json.dumps({"pid": os.getpid(), "began": mine["began"]}) + "\n")
    except Exception:
        pass


def serving(db: Path, *, look=leftovers.look) -> str:
    """A sentence when a server recorded here is still the same running process, else ''."""
    try:
        said = json.loads((Path(db).parent / SERVING).read_text())
        now = look(int(said["pid"]))
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    if now is not None and now["began"] == said.get("began") and int(said["pid"]) != os.getpid():
        return f"a Pokepod server is running here (process {said['pid']}): stop it first, or reinstall from Settings"
    return ""


# --- finding ----------------------------------------------------------------------------------------------------------

def _size(path: Path) -> int:
    try:
        if path.is_symlink() or path.is_file():
            return path.lstat().st_size
        total = 0
        for root, _dirs, files in os.walk(path):
            for f in files:
                try:
                    total += os.lstat(os.path.join(root, f)).st_size
                except OSError:
                    pass
        return total
    except OSError:
        return 0


def _tree_problem(path: Path, run) -> str:
    """What is wrong with removing this checkout: unsaved changes, commits not pushed, or not being able to tell."""
    def git(*args):
        return run(["git", "-C", str(path), *args], capture_output=True, text=True, timeout=30)
    try:
        status = git("status", "--porcelain")
        if status.returncode != 0:
            return "is not a git checkout, so it cannot be checked for unsaved work"
        dirty = []
        for row in status.stdout.splitlines():
            name = row[3:].strip().strip('"')
            if row.startswith("??") and (path / name).is_symlink():
                continue  # a link Pokepod made to carry an env file in: not work
            dirty.append(row)
        if dirty:
            return f"has {len(dirty)} changed file(s) not committed"
        # commits only this checkout's branch has: not on any remote and not on any other branch of the repository
        branch = git("symbolic-ref", "-q", "HEAD").stdout.strip()
        exclude = [f"--exclude={branch.removeprefix('refs/heads/')}"] if branch else []
        ahead = git("rev-list", "--count", "HEAD", "--not", "--remotes", *exclude, "--branches")
        if ahead.returncode == 0 and ahead.stdout.strip().isdigit() and int(ahead.stdout.strip()) > 0:
            return f"has {ahead.stdout.strip()} commit(s) that are not pushed anywhere"
        return ""
    except (OSError, subprocess.SubprocessError):
        return "could not be checked for unsaved work"


def find(*, db: Path, config: Path, runs_dir: Path, started_dir: Path, repos: tuple[str, ...] = (), look=leftovers.look,
         run=subprocess.run, check_server: bool = True) -> Found:
    db, config, runs_dir, started_dir = Path(db), Path(config), Path(runs_dir), Path(started_dir)
    items: list[Item] = []

    def add(group: str, path: Path, label: str = "") -> None:
        if path.exists() or path.is_symlink():
            items.append(Item(group, str(path), _size(path), label))

    add(plan_of.SETTINGS, config)
    add(plan_of.SETTINGS, config.with_name("pokepod.lock"))
    for suffix in ("", "-wal", "-shm"):
        add(plan_of.DATA, db.with_name(db.name + suffix))
    add(plan_of.SESSIONS, db.parent / "sessions")
    known = set(RUN_FOLDERS) | {"worktrees"}
    for name in RUN_FOLDERS:
        add(plan_of.RUNS, runs_dir / name)
    trees: list[Tree] = []
    if (runs_dir / "worktrees").is_dir():
        for d in sorted(p for p in (runs_dir / "worktrees").iterdir() if p.is_dir()):
            add(plan_of.WORKTREES, d)
            trees.append(Tree(str(d), _tree_problem(d, run)))
    for name in (leftovers.FILE, leftovers.FILE + ".lock"):
        add(plan_of.STARTED, started_dir / name)
    add(plan_of.BACKUPS, db.parent / BACKUP_DIR)
    for pattern, where in ((db.name + ".bak-*", db.parent), (config.name + ".bak-*", config.parent)):
        for p in sorted(where.glob(pattern)):
            add(plan_of.BACKUPS, p)
    if runs_dir.is_dir():
        for p in sorted(runs_dir.iterdir()):
            if p.name not in known:
                add(plan_of.OTHER, p)

    running: list[str] = []
    if (started_dir / leftovers.FILE).exists():  # looking must not make the folder
        try:
            for record, verdict in leftovers.survey(where=started_dir, look=look):
                if verdict == judging.OWNED:
                    running.append(f"an app or agent session is running (process {record.pid}): stop the run first")
        except OSError:
            pass
    if check_server:
        said = serving(db, look=look)
        if said:
            running.append(said)
    protected = tuple(str(Path(os.path.expanduser(r)).resolve()) for r in repos) + (str(Path.home().resolve()),)
    return Found(tuple(items), tuple(trees), tuple(running), protected)


# --- backup and restore -----------------------------------------------------------------------------------------------

def _private(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)


def backup(*, db: Path, config: Path, clock: Callable[[], float] = time.time) -> Path:
    """A dated archive of the database (copied through SQLite, so it is whole) and the config, readable only by this
    person. Sessions and env links are not in it. It lives where a reinstall does not remove it."""
    db, config = Path(db), Path(config)
    folder = db.parent / BACKUP_DIR
    _private(folder)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(clock()))
    target = folder / f"pokepod-{stamp}.tar.gz"
    n = 1
    while target.exists():
        n += 1
        target = folder / f"pokepod-{stamp}-{n}.tar.gz"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with tempfile.TemporaryDirectory() as scratch, os.fdopen(fd, "wb") as handle, tarfile.open(fileobj=handle, mode="w:gz") as tar:
        if db.exists():
            copy = Path(scratch) / "pokepod.sqlite"
            src = sqlite3.connect(str(db))
            dst = sqlite3.connect(str(copy))
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            tar.add(copy, arcname="pokepod.sqlite")
        if config.exists():
            tar.add(config, arcname="workflow.json")
        lock = config.with_name("pokepod.lock")
        if lock.exists():
            tar.add(lock, arcname="pokepod.lock")
        manifest = json.dumps({"made": stamp, "has_database": db.exists(), "has_config": config.exists()}).encode()
        info = tarfile.TarInfo("MANIFEST.json")
        info.size = len(manifest)
        tar.addfile(info, BytesIO(manifest))
    return target


class RestoreError(Exception):
    pass


def restore(archive: Path, *, db: Path, config: Path) -> list[str]:
    """Put a backup's database and config back. Only the four names a backup holds are read, as plain files."""
    archive, db, config = Path(archive), Path(db), Path(config)
    if not archive.is_file():
        raise RestoreError(f"no backup at {archive}")
    found: dict[str, bytes] = {}
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar.getmembers():
                if member.name not in ARCHIVE_NAMES or not member.isfile():
                    raise RestoreError(f"{archive.name} holds {member.name!r}, which a Pokepod backup does not, so it was not restored")
                found[member.name] = tar.extractfile(member).read()  # type: ignore[union-attr]
    except (tarfile.TarError, OSError, EOFError) as e:
        raise RestoreError(f"{archive.name} is not a readable backup: {e}") from e
    if "pokepod.sqlite" not in found and "workflow.json" not in found:
        raise RestoreError(f"{archive.name} holds neither a database nor a config")
    done = []
    if "pokepod.sqlite" in found:
        for suffix in ("-wal", "-shm"):
            db.with_name(db.name + suffix).unlink(missing_ok=True)
        db.parent.mkdir(parents=True, exist_ok=True)
        db.write_bytes(found["pokepod.sqlite"])
        done.append(str(db))
    if "workflow.json" in found:
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_bytes(found["workflow.json"])
        done.append(str(config))
    if "pokepod.lock" in found:
        config.with_name("pokepod.lock").write_bytes(found["pokepod.lock"])
    return done


# --- doing it ---------------------------------------------------------------------------------------------------------

@dataclass
class Report:
    removed: list[str] = field(default_factory=list)
    backup: Path | None = None
    memory_rows: int = 0
    errors: list[str] = field(default_factory=list)
    orphans_stopped: int = 0


def _safe(path: Path, roots: tuple[Path, ...], protected: tuple[str, ...], named_file: bool = False) -> bool:
    """A path may be removed only if it is strictly inside a folder Pokepod owns and is not, or does not hold, one of the
    person's own folders. A file Pokepod names itself (the database, the config) may sit in a repository's folder; a
    folder may not."""
    try:
        resolved = path.resolve() if not path.is_symlink() else path.parent.resolve() / path.name
    except OSError:
        return False
    text = str(resolved)
    inside = any(text.startswith(str(r.resolve()) + os.sep) for r in roots)
    if not inside:
        return False
    for q in protected:
        if text == q or q.startswith(text + os.sep):
            return False
        if text.startswith(q + os.sep) and q != str(Path.home().resolve()) and not named_file:
            return False  # inside one of their repositories
    return True


def _copy_memory(old: Path, new: Path) -> int:
    """Copy the memory tables' rows from the old database into the fresh one, for the columns both have."""
    copied = 0
    conn = sqlite3.connect(str(new))
    try:
        conn.execute("attach database ? as old", (str(old),))
        for table in MEMORY_TABLES:
            mine = [r[1] for r in conn.execute(f"pragma main.table_info({table})")]
            theirs = {r[1] for r in conn.execute(f"pragma old.table_info({table})")}
            cols = [c for c in mine if c in theirs]
            if not cols:
                continue
            names = ", ".join(f'"{c}"' for c in cols)
            cur = conn.execute(f"insert or ignore into main.{table} ({names}) select {names} from old.{table}")
            copied += max(cur.rowcount, 0)
        conn.commit()
        conn.execute("detach database old")
    finally:
        conn.close()
    return copied


def _remove(item: Item, run) -> None:
    """Remove one item. A ticket checkout is unregistered from its repository first (`git worktree remove`), so the
    repository is left clean; its branches stay."""
    path = Path(item.path)
    repo: Path | None = None
    if item.group == plan_of.WORKTREES and path.is_dir() and (path / ".git").exists():
        common = run(["git", "-C", str(path), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                     capture_output=True, text=True, timeout=30)
        if common.returncode == 0 and common.stdout.strip():
            repo = Path(common.stdout.strip()).parent
            run(["git", "-C", str(repo), "worktree", "remove", "--force", str(path)], capture_output=True, text=True, timeout=60)
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.exists():
        shutil.rmtree(path)
    if repo is not None and repo.exists():
        run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True, text=True, timeout=60)


def execute(plan: Plan, found: Found, *, db: Path, config: Path, roots: tuple[Path, ...], migrate: Callable[[Path], None],
            started_dir: Path, make_backup: bool = True, clock: Callable[[], float] = time.time, look=leftovers.look,
            run=subprocess.run) -> Report:
    """Remove what the plan removes, after a backup, then rebuild the database from zero. Refuses a blocked plan."""
    report = Report()
    if not plan.ok:
        raise RuntimeError("; ".join(plan.blocked))
    db, config = Path(db), Path(config)
    if make_backup:
        report.backup = backup(db=db, config=config, clock=clock)  # before anything goes: a failure here stops it all
    if (Path(started_dir) / leftovers.FILE).exists():
        stopped = leftovers.stop(leftovers.orphans(where=started_dir, look=look), where=started_dir, look=look)
        report.orphans_stopped = len(stopped)
    memory_copy = None
    if plan.keep_memory and db.exists():
        memory_copy = Path(tempfile.mkdtemp(prefix="pokepod-memory-")) / "old.sqlite"
        src = sqlite3.connect(str(db))
        dst = sqlite3.connect(str(memory_copy))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
    for item in plan.remove:
        path = Path(item.path)
        if not _safe(path, roots, found.protected, named_file=item.group in (plan_of.SETTINGS, plan_of.DATA, plan_of.STARTED)):
            report.errors.append(f"{item.path}: not removed, it is not inside a folder Pokepod owns")
            continue
        try:
            _remove(item, run)
            report.removed.append(item.path)
        except OSError as e:
            report.errors.append(f"{item.path}: {e.strerror or e}")
    migrate(db)  # a new database, every step from zero: the same schema a new install gets
    if memory_copy is not None:
        try:
            report.memory_rows = _copy_memory(memory_copy, db)
        finally:
            shutil.rmtree(memory_copy.parent, ignore_errors=True)
    return report


def scratch(folder: Path, migrate: Callable[[Path], None]) -> Path:
    """An empty, private data folder with a current database in it, for running the wizard without the real install."""
    folder = Path(folder).expanduser()
    if folder.exists() and any(folder.iterdir()):
        raise FileExistsError(f"{folder} is not empty. Pick a new folder, or run `POKEPOD_HOME={folder} pokepod reinstall --yes` to empty it.")
    _private(folder)
    migrate(folder / "pokepod.sqlite")
    return folder
