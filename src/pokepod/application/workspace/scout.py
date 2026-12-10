"""The environment scout: works out how an app is run, tries it, reads what it says, and writes the note every agent starts from.

It runs when a repo or app is attached, when an app fails to start or render, once after an upgrade for each saved app, and
when the repo's run instructions changed since the note was written. Never on every ticket. One run for a repo at a time.

A run goes through the app's candidate commands, best first (the finder builds each from a script that exists, in a fixed shape;
nothing a README says is run). For each it checks what the command takes (a live login, Docker, containers, variables by
name), starts it the way agents will in a scratch checkout holding only the files a person approved, and reads the first
error: a missing variable (by name), an untracked file that is not in this checkout, an expired login, a service that is not up,
a port in use, a script that is not the way to run it. It stops after a bounded number of starts and records what it found even
when the app did not start. It asks the person only for what it cannot know or must not take.

Nothing here reads a value into a note, a record, a log or a message: the env files' values are held in memory only to be taken
out of what the app printed.
"""

from __future__ import annotations

import threading
from typing import Callable, Protocol

from pokepod.application.ports.memory import NoteStore
from pokepod.domain.shared import start_error
from pokepod.domain.workspace import app_prereqs, credential_files, scout as rules

ATTACH, FAILED, UPGRADE, STALE, MANUAL = "attach", "failed", "upgrade", "stale", "manual"
PERSON_FIXES = (start_error.MISSING_VAR, start_error.MISSING_FILE, start_error.EXPIRED_LOGIN, start_error.SERVICE_DOWN,
                start_error.MISSING_TOOL, start_error.MISSING_DEPS, start_error.WRONG_NODE)


class Environment(Protocol):
    """What the scout needs from this machine. Real in the container, fake in tests."""
    def candidates(self, root: str) -> list[dict]: ...  # best first: {command, docs, docs_broken, prereqs, source, ...}
    def checks(self, cand: dict, confirmed: str) -> list[dict]: ...  # each prerequisite with its state
    def start(self, command: str, tree: str) -> dict: ...  # {ok, message, tail, state}
    def tree(self, carry: dict): ...  # a context manager: a scratch checkout holding only the approved files
    def untracked(self) -> list[str]: ...  # env files in the main checkout that git does not track
    def names_in(self, path: str) -> list[str]: ...  # variable names in an env file
    def secrets(self, paths: list[str]) -> set[str]: ...  # values to keep out of text; never returned to anyone
    def signature(self, root: str) -> str: ...  # the repo's run instructions as they are now
    def commit(self) -> str: ...


def _short(command: str) -> str:
    return " ".join(command.replace("{port}", "").split())[:80]


class Scout:
    def __init__(self, *, notes: NoteStore, env: Environment, repo: str, clock: Callable[[], float],
                 attempts: Callable[[], int] = lambda: rules.DEFAULT_ATTEMPTS, carried: Callable[[], dict] = dict,
                 profile_ok: Callable[[str], str] = lambda app: "", advise: Callable[[dict], None] | None = None,
                 lease: Callable[[], Callable[[], None] | None] | None = None,
                 slot: Callable[[], tuple[Callable[[], None] | None, str]] | None = None):
        self._notes, self._env, self._repo, self._clock = notes, env, repo, clock
        self._attempts, self._carried, self._profile_ok, self._advise = attempts, carried, profile_ok, advise
        self._lock = threading.Lock()
        self._lease = lease  # takes the repo's scout slot across processes: returns what releases it, or None while it is taken
        self._slot = slot  # one of the agent runs in flight: (what releases it, "") or (None, why there is no room)
        self._busy = False
        self._denied: set[str] = set()
        self.progress: dict[str, str] = {}  # app -> what the scout is doing now, for the page

    # --- reading ------------------------------------------------------------------------------------------------

    def note(self, app: str) -> dict | None:
        return self._notes.get(self._repo, app)

    def is_stale(self, app: str, root: str = "") -> bool:
        return rules.stale(self.note(app), self._env.signature(root))

    def brief(self, app: str, root: str = "") -> str:
        """What describe_app gives an agent: the note as data, marked stale when the repo's instructions changed."""
        return rules.brief(self.note(app), self.is_stale(app, root))

    def save_edit(self, app: str, text: str) -> None:
        """The person's own words about running the app. Kept with the note; a run never overwrites it."""
        note = self.note(app)
        if note is None:
            return
        self._notes.put(self._repo, app, {**note, "edited": rules.clean(" ".join(str(text).split())[:600])})

    def decide_file(self, app: str, path: str, decision: str) -> bool:
        """Record the person's yes or no on carrying one untracked file into worktrees. Only files the scout found."""
        if decision not in ("link", "copy", "no"):
            return False
        note = self.note(app)
        if note is None or path not in {c["path"] for c in note["carry_files"]}:
            return False
        note["carry_files"] = [{**c, "decision": decision} if c["path"] == path else c for c in note["carry_files"]]
        self._notes.put(self._repo, app, note)
        return True

    # --- running ------------------------------------------------------------------------------------------------

    def run(self, app: dict, trigger: str = MANUAL) -> dict:
        """One scout run for one app. A second run for the repo while one is going does nothing and says so."""
        busy = {"app": app["name"], "busy": True, "summary": "The scout is already looking at this repo."}
        if not self._lock.acquire(blocking=False):
            return busy
        release_slot = (lambda: None)
        if self._slot is not None:  # a scout run counts as one agent run: it waits for room like the others do
            got, why = self._slot()
            if got is None:
                self._lock.release()
                return {**busy, "waiting": True, "summary": f"The scout is waiting for room: {why}. Run it again when a run has finished."}
            release_slot = got
        release = (lambda: None)
        if self._lease is not None:
            release = self._lease()
            if release is None:
                release_slot()
                self._lock.release()
                return busy
        try:
            self._busy = True
            return self._run(app, trigger)
        finally:
            self._busy = False
            self.progress.pop(app["name"], None)
            release()
            release_slot()
            self._lock.release()

    @property
    def busy(self) -> bool:
        return self._busy

    def _run(self, app: dict, trigger: str) -> dict:
        name, root = app["name"], app.get("root", "")
        old = self.note(name)
        env = self._env
        self.progress[name] = f"Scout is trying {name}"
        untracked = env.untracked()
        held = {p: env.names_in(p) for p in untracked}
        secrets = env.secrets(untracked)  # kept in memory to take values out of what the app prints
        decisions = self._carried()
        carry = rules.carry_decisions([], decisions)
        self._denied = {p for p, how in decisions.items() if how == "no"} | {
            c["path"] for c in (old or {}).get("carry_files", []) if c.get("decision") == "no"}
        budget, used = self._attempts(), 0
        cands = env.candidates(root)
        cands.sort(key=lambda c: rules.failed_before(old, c["command"]))  # what failed for being the wrong script goes last
        run: dict = {"app": name, "root": root, "prerequisites": [], "variables": [], "carry_files": [], "known_errors": [],
                     "tried": [], "asks": []}
        outcome, chosen = "unresolved", None
        for cand in cands:
            if used >= budget:
                break
            command = cand["command"]
            self.progress[name] = f"Scout is trying {name}: {_short(command)}"
            rows = env.checks(cand, self._profile_ok(name))
            self._note_prerequisites(run, rows, held, carry)
            stopped = [r for r in rows if r["state"] == app_prereqs.CONFIRM]
            if stopped:  # a production-looking profile is never used without an explicit confirm
                run["asks"] += [r["fix"] for r in stopped]
                run["tried"].append({"command": command, "outcome": "needs_confirm", "line": stopped[0]["label"]})
                outcome = "needs_person"
                break
            blocked = [r for r in rows if r["kind"] in ("aws", "docker", "container") and r["state"] != app_prereqs.MET
                       and not r.get("unknown")]
            if blocked:  # fixable only by the person: say what, and do not start
                run["asks"] += [r["fix"] for r in blocked if r["fix"]]
                run["tried"].append({"command": command, "outcome": "prerequisite", "line": "; ".join(r["label"] for r in blocked)})
                outcome = "needs_person"
                if cand.get("docs"):
                    break
                continue
            result = self._try(run, cand, used, budget, carry, held, secrets)
            used += result["used"]
            if result["ok"]:
                outcome, chosen = "runs", cand
                break
            if result["person"]:
                outcome = "needs_person"
                if cand.get("docs") or not any(c.get("docs") for c in cands):
                    break
        if used >= budget and outcome != "runs":
            run["asks"].append(f"The scout stopped after {used} tries; run it again after fixing what it found.")
        run.update(outcome=outcome, commit=env.commit(), signature=env.signature(root), written_at=int(self._clock()))
        if chosen:
            run.update(command=chosen["command"], source=((chosen.get("docs") or {}).get("source")
                                                          or chosen.get("source", "")), runs_where=root or "the repo root")
        note = rules.merge(old, run, secrets)
        if note["outcome"] == "runs":  # it runs now: what stopped an earlier run is history, not a to-do
            note["asks"] = []
        self._notes.put(self._repo, name, note)
        # a run nobody asked for (attach, upgrade, stale note) asks a model only when the rules could not tell what is wrong;
        # when a start failed or the person asked, it is asked whenever the app still does not run
        ask = note["outcome"] != "runs" and (note["outcome"] == "unresolved" or trigger in (FAILED, MANUAL))
        if ask and self._advise is not None:
            used = None
            self.progress[name] = f"Scout is asking a model about {name}: the app does not run yet"
            try:
                used = self._advise({"app": app, "trigger": trigger})
            except Exception:
                pass  # an agent that could not run leaves the note as the rules wrote it
            note = self.note(name) or note
            if used:
                note = {**note, "model_used": used}
                self._notes.put(self._repo, name, note)
        return {"app": name, "trigger": trigger, "outcome": note["outcome"], "note": note, "tried": note["tried"],
                "asks": note["asks"], "summary": rules.summary(note)}

    def _note_prerequisites(self, run: dict, rows: list[dict], held: dict, carry: dict) -> None:
        for r in rows:
            how = r["fix"] or {"aws": "an AWS login that is live", "docker": "Docker running",
                               "container": "the container up", "build": f"`{r.get('command', '')}` run before the app starts",
                               "seed": f"`{r.get('command', '')}` run once", "migrate": f"`{r.get('command', '')}` run once",
                               "tool": "installed", "node": "the Node version the repo asks for"}.get(r["kind"], "set")
            run["prerequisites"].append({"kind": r["kind"], "label": r["label"], "how": how, "state": r["state"]})
            if r["kind"] == "env":
                name = r["label"].split(" ")[0]
                run["variables"].append({"name": name, "file": next((p for p, names in held.items() if name in names), ""),
                                         "state": r["state"]})
                if r["state"] != app_prereqs.MET:
                    self._ask_for_variable(run, name, held, decided=carry)

    def _registry_file(self, held: dict, carry: dict) -> str:
        """An untracked registry login file (`.npmrc`) the person has not decided about, or "" when there is none to ask for."""
        for path in held:
            if credential_files.kind(path) == credential_files.REGISTRY and path not in carry and path not in self._denied:
                return path
        return ""

    def _ask_for_variable(self, run: dict, name: str, held: dict, decided: dict | None = None) -> None:
        path = next((p for p, names in held.items() if name in names), "")
        if path and path in self._denied:
            run["asks"].append(f"Set `{name}` another way: you chose not to carry `{path}` into ticket checkouts.")
        elif path and path not in (decided or {}):
            self._ask_to_carry(run, path, held)
        else:
            run["asks"].append(f"Set `{name}` (in your environment or an env file).")

    def _ask_to_carry(self, run: dict, path: str, held: dict, why: str = "") -> None:
        if not any(c["path"] == path for c in run["carry_files"]):
            run["carry_files"].append({"path": path, "holds": held.get(path, [])[:60], "decision": "ask"})
        run["asks"].append((why + " " if why else "") + f"`{path}` is not tracked by git, so ticket checkouts do not have it. "
                           "Allow Pokepod to link it into them? Agents running there will be able to read it.")

    def _try(self, run: dict, cand: dict, used: int, budget: int, carry: dict, held: dict, secrets: set) -> dict:
        """Start one candidate, and while it fails for something the scout can tell apart, read it and go on. {ok, person, used}."""
        command, tries, last = cand["command"], 0, None
        while used + tries < budget:
            tries += 1
            with self._env.tree(carry) as tree:
                res = self._env.start(command, tree)
            if res.get("ok"):
                run["tried"].append({"command": command, "outcome": "runs", "line": ""})
                return {"ok": True, "person": False, "used": tries}
            if res.get("install"):  # the checkout's install failed, so the start could not have worked: say that, not "wrong script"
                inst = res["install"]
                line = rules.clean(inst["line"], secrets)
                run["known_errors"].append({"kind": "install_failed", "name": inst["kind"], "line": line, "fix": inst["fix"],
                                            "at": int(self._clock())})
                run["tried"].append({"command": command, "outcome": "install_failed", "line": line})
                login = self._registry_file(held, carry) if inst["kind"] == "registry_auth" else ""
                if login:  # the registry wants a login and a login file exists that tickets do not have: that is the question
                    self._ask_to_carry(run, login, held, "Registry login needed.")
                else:
                    run["asks"].append(inst["fix"] or "Install the repo's dependencies by hand once, then try again.")
                return {"ok": False, "person": True, "used": tries}
            said = res.get("finding") or {}
            if said.get("kind") in ("other_port", "ipv6_only"):  # the start itself saw it listening somewhere it was not told to
                found = start_error.Finding(said["kind"], rules.clean(said.get("line", ""), secrets), str(said.get("name", "")))
            else:
                found = start_error.find((res.get("tail") or "") + "\n" + (res.get("message") or ""), secrets)
            kind = found.kind if found else start_error.OTHER
            line = found.line if found else rules.clean((res.get("message") or "did not start").splitlines()[0], secrets)
            entry = {"kind": kind, "name": found.name if found else "", "line": line,
                     "fix": start_error.fix_for(found) if found else "", "at": int(self._clock())}
            run["known_errors"].append(entry)
            run["tried"].append({"command": command, "outcome": kind, "line": line})
            if (kind, entry["name"]) == last:
                return {"ok": False, "person": kind in PERSON_FIXES, "used": tries}  # the same error twice: nothing changed
            last = (kind, entry["name"])
            if kind == start_error.MISSING_VAR:
                self._ask_for_variable(run, entry["name"], held, decided=carry)
                run["variables"].append({"name": entry["name"], "file": next(
                    (p for p, names in held.items() if entry["name"] in names), ""), "state": "missing"})
                return {"ok": False, "person": True, "used": tries}
            if kind == start_error.MISSING_FILE:
                path = next((p for p in held if p == entry["name"] or p.endswith("/" + entry["name"].lstrip("./"))
                             or entry["name"].endswith(p)), "")
                if path and path in self._denied:
                    run["asks"].append(f"`{path}` is needed, and you chose not to carry it into ticket checkouts.")
                elif path and path not in carry:
                    self._ask_to_carry(run, path, held)
                else:
                    run["asks"].append(f"`{entry['name']}` is needed and is not in this checkout.")
                return {"ok": False, "person": True, "used": tries}
            if kind in (start_error.EXPIRED_LOGIN, start_error.MISSING_TOOL, start_error.MISSING_DEPS, start_error.WRONG_NODE):
                run["asks"].append(entry["fix"])
                return {"ok": False, "person": True, "used": tries}
            if kind == start_error.SERVICE_DOWN:
                run["asks"].append(entry["fix"])
                return {"ok": False, "person": True, "used": tries}
            if kind == start_error.PORT_IN_USE:
                continue  # the next start takes a free port
            return {"ok": False, "person": False, "used": tries}  # the wrong script, or something unrecognised: the next candidate
        return {"ok": False, "person": False, "used": tries}
