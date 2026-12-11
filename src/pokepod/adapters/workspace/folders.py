"""Finding a repo on this machine, for the setup page's folder picker.

Read only, folder names only, and only inside the home folder: a path that leads out of it (by `..` or a symlink) is
refused, hidden folders are not listed, and no file's contents are returned."""

from __future__ import annotations

import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pokepod.domain.workspace.repo_path import expanded, remote_parts

LIKELY = ("code", "src", "dev", "projects")
SKIP = {"node_modules", "vendor", "venv", "__pycache__", "Library", "Applications", "Pictures", "Music", "Movies"}
MOST_FOLDERS = 500
MOST_REPOS = 400
MOST_SHOWN = 30
SEARCH_SECONDS = 8.0


class Outside(ValueError):
    """The folder is not inside the home folder, so Pokepod does not look at it."""


def _home() -> Path:
    return Path.home().resolve()


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _within_home(path: str) -> Path:
    home = _home()
    asked = Path(os.path.abspath(expanded(path) or str(home)))
    real = asked.resolve()
    if not _inside(real, home):
        raise Outside(f"{asked} is outside your home folder. Pokepod only looks inside it.")
    return real


def _git(path: Path, *args: str) -> str | None:
    # A folder found by searching is not trusted: nothing in its own config may run a program here.
    argv = ["git", "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", "--no-optional-locks", "-C", str(path)]
    try:
        proc = subprocess.run([*argv, *args], capture_output=True, text=True, check=False, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def _is_repo(folder: Path) -> bool:
    return (folder / ".git").exists()


def _children(folder: Path) -> list[Path]:
    try:
        return sorted((p for p in folder.iterdir() if not p.name.startswith(".") and p.is_dir()), key=lambda p: p.name.lower())
    except OSError:
        return []


def listing(path: str = "") -> dict:
    """{path, crumbs: [{name, path}], folders: [{name, path, git}], git, message}."""
    home, here = _home(), _within_home(path)
    if not here.is_dir():
        return {"path": str(here), "crumbs": [], "folders": [], "git": False, "message": f"{here} is not a folder on this machine."}
    folders = [{"name": p.name, "path": str(p), "git": _is_repo(p)} for p in _children(here) if _inside(p.resolve(), home)]
    crumbs, walk = [{"name": "Home", "path": str(home)}], home
    for part in here.relative_to(home).parts:
        walk = walk / part
        crumbs.append({"name": part, "path": str(walk)})
    message = "" if folders else "No folders in here."
    if len(folders) > MOST_FOLDERS:
        folders, message = folders[:MOST_FOLDERS], f"Showing the first {MOST_FOLDERS} folders. Search by name for the rest."
    return {"path": str(here), "crumbs": crumbs, "folders": folders, "git": _is_repo(here), "message": message}


def _origin(path: Path) -> tuple[str, str]:
    return remote_parts(_git(path, "remote", "get-url", "origin") or "")


def _default_branch(path: Path) -> str:
    head = _git(path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if head:
        return head.split("/", 1)[-1]
    return next((b for b in ("main", "master") if _git(path, "rev-parse", "--verify", "-q", f"refs/heads/{b}") is not None), "")


def repo_name(path: Path) -> str:
    return re.sub(r"^[^a-z0-9]+", "", re.sub(r"[^a-z0-9_.-]+", "-", path.name.lower())) or "repo"


def describe(path: Path) -> dict:
    host, slug = _origin(path)
    status = _git(path, "status", "--porcelain", "--untracked-files=no")
    return {"path": str(path), "name": repo_name(path), "host": host, "remote": slug if host else "",
            "branch": _git(path, "branch", "--show-current") or "", "default_branch": _default_branch(path),
            "clean": status == "", "worktree": (path / ".git").is_file()}


def _walk(roots: list[tuple[Path, int]], excluded: list[Path], seconds: float = SEARCH_SECONDS) -> list[Path]:
    """Git repos under each root, to its depth. Symlinked folders are not followed."""
    home, found, seen = _home(), [], set()
    until = time.monotonic() + seconds

    def walk(folder: Path, left: int) -> None:
        if time.monotonic() > until or len(found) >= MOST_REPOS or any(_inside(folder, x) for x in excluded):
            return
        if _is_repo(folder):
            if folder not in seen:
                seen.add(folder)
                found.append(folder)
            if folder != home:  # a home folder under git is itself a repo, with everything else inside it
                return
        if left:
            for child in _children(folder):
                if child.name not in SKIP and not child.is_symlink():
                    walk(child, left - 1)

    for root, depth in roots:
        real = root.resolve()
        if real.is_dir() and _inside(real, home):
            walk(real, depth)
    return found


def search(query: str, linked: list[str] = (), excluded: list[str] = ()) -> dict:
    """The git repos whose folder name or remote holds `query`: {groups: [{remote, repos: [...]}], message}. Folders with
    one remote are one group, with the likeliest to be the one meant marked, and why each other one is less so."""
    query = query.strip().lower()
    if len(query) < 2:
        return {"groups": [], "message": "Type two letters or more of the repo's name."}
    home = _home()
    roots = [(home / name, 3) for name in LIKELY]
    roots += [(Path(expanded(p)).parent, 1) for p in linked if Path(expanded(p)).parent.resolve() != home]
    roots.append((home, 2))
    repos = _walk(roots, [Path(expanded(x)).resolve() for x in excluded if x])
    with ThreadPoolExecutor(8) as pool:  # git is asked about many folders; one at a time takes seconds
        origins = dict(zip(repos, pool.map(_origin, repos)))
    matched = [p for p in repos if query in p.name.lower() or query in origins[p][1].lower()]
    remotes = {origins[p] for p in matched if origins[p][0]}
    matched += [p for p in repos if p not in matched and origins[p] in remotes]
    with ThreadPoolExecutor(8) as pool:
        described = list(pool.map(describe, matched[:MOST_SHOWN]))
    together: dict = {}
    for p, row in zip(matched, described):
        together.setdefault(origins[p] if origins[p][0] else p, []).append(row)
    groups = [{"remote": rows[0]["remote"], "repos": _ranked(rows)} for rows in together.values()]
    groups.sort(key=lambda g: (query not in g["repos"][0]["name"], g["repos"][0]["name"]))
    message = "" if groups else f"No git repo with “{query}” in its name or remote. Browse for it, or type its folder."
    if len(matched) > MOST_SHOWN:
        message = f"Showing {MOST_SHOWN} of {len(matched)}. Type more to narrow it."
    return {"groups": groups, "message": message}


def _ranked(rows: list[dict]) -> list[dict]:
    """The likeliest first: on the default branch, nothing uncommitted, a clone rather than a worktree, the shortest name."""
    on_default = lambda r: bool(r["branch"]) and r["branch"] == r["default_branch"]  # noqa: E731
    rows = sorted(rows, key=lambda r: (not on_default(r), not r["clean"], r["worktree"], len(Path(r["path"]).name), r["path"]))
    if len(rows) < 2:
        return rows
    for i, r in enumerate(rows):
        why = []
        if not on_default(r):
            why.append(f"on branch {r['branch']}" if r["branch"] else "no branch checked out")
        if not r["clean"]:
            why.append("has uncommitted changes")
        if r["worktree"]:
            why.append("a git worktree of another folder")
        r["suggested"] = i == 0
        r["why"] = "" if i == 0 else ", ".join(why) or "another copy of the same repo"
    return rows


def nearby(linked: list[str], excluded: list[str] = (), most: int = 12) -> list[dict]:
    """Repos a person with these linked may want too: the clones beside them, and others whose remote is in the same
    organization. One folder for each remote, never one already linked, never a git worktree. Each is describe() plus `why`."""
    if not linked:
        return []
    home = _home()
    mine = [Path(expanded(p)).resolve() for p in linked]
    parents = {p.parent for p in mine if p.parent != home}
    roots = [(p, 1) for p in sorted(parents)] + [(home / name, 2) for name in LIKELY]
    repos = [p for p in _walk(roots, [Path(expanded(x)).resolve() for x in excluded if x], seconds=2.0)
             if p not in mine and (p / ".git").is_dir()]
    with ThreadPoolExecutor(8) as pool:
        origins = dict(zip(mine + repos, pool.map(_origin, mine + repos)))
    org = lambda origin: (origin[0], origin[1].split("/")[0]) if origin[0] and "/" in origin[1] else None  # noqa: E731
    orgs = {org(origins[p]) for p in mine} - {None}
    taken = {origins[p] for p in mine if origins[p][0]}
    found: dict = {}
    for p in repos:
        origin = origins[p]
        why = (f"same organization, {origin[1].split('/')[0]}" if org(origin) in orgs
               else "beside a linked repo" if p.parent in parents else "")
        if why and origin not in taken:
            found.setdefault(origin if origin[0] else p, []).append((p, why))
    out = []
    for rows in found.values():
        best = _ranked([{**describe(p), "why": why} for p, why in rows[:5]])[0]
        best["why"] = dict((str(p), w) for p, w in rows)[best["path"]]
        out.append(best)
    return sorted(out, key=lambda r: (not r["why"].startswith("same"), r["name"]))[:most]


def check(path: str) -> dict:
    """What a folder is, before it is saved: {ok, message, parent, repo: describe() or None}."""
    def no(message: str, parent: str = "") -> dict:
        return {"ok": False, "message": message, "parent": parent, "repo": None}

    if not path.strip():
        return no("")
    try:
        real = _within_home(path)
    except Outside as e:
        return no(f"{e} A typed path can still be saved, and is checked then.")
    if not real.exists():
        return no(f"{real} does not exist on this machine.")
    if not real.is_dir():
        return no(f"{real} is a file, not a folder.")
    top = _git(real, "rev-parse", "--show-toplevel")
    if top is None:
        if _git(real, "rev-parse", "--is-bare-repository") != "true":
            return no(f"{real} is not a git repository.")
    elif Path(top).resolve() != real:
        parent = Path(top).resolve()
        inside = str(parent) if _inside(parent, _home()) else ""
        return no(f"{real} is a folder inside the git repo {parent}, not the repo itself.", inside)
    repo = describe(real)
    parts = ["Git repo: yes."]
    parts.append(f"Remote: {repo['host']}/{repo['remote']}." if repo["remote"] else "Remote: none.")
    parts.append(f"Default branch: {repo['default_branch']}." if repo["default_branch"] else "Default branch: not known.")
    if repo["branch"] and repo["branch"] != repo["default_branch"]:
        parts.append(f"Checked out: {repo['branch']}.")
    parts.append("Clean: yes." if repo["clean"] else "Clean: no, it has uncommitted changes.")
    return {"ok": True, "message": " ".join(parts), "parent": "", "repo": repo}
