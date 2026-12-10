"""Fix memory: keep what a person did to unblock a flag, score whether it worked, and find it again by meaning.

Everything stays on this machine. With memory off nothing is captured and agents are told so. Nothing here changes what a
role may do: a past fix reaches an agent as data, and a setting is applied only by a person pressing Apply.
"""

from __future__ import annotations

import json
from typing import Callable

from pokepod.application.ports.memory import Embedder, FixStore, NoteStore
from pokepod.domain.board import fix_memory as rules


class FixMemory:
    def __init__(self, *, store: FixStore, embedder: Embedder, clock: Callable[[], float], config,
                 history: Callable[[str], list], runs: Callable[[str], list[int]], repo: str = "",
                 setting_changes: Callable[[int], list[dict]] = lambda since: [],
                 last_changed: Callable[[], dict] = dict, notes: NoteStore | None = None, note_repo: str = ""):
        self._notes, self._note_repo = notes, note_repo  # the scout's app notes: a person's answer about an app lands there too
        self._store, self._embedder, self._clock, self._cfg = store, embedder, clock, config
        self._history, self._runs, self._repo = history, runs, repo
        self._setting_changes, self._last_changed = setting_changes, last_changed

    @property
    def on(self) -> bool:
        return bool(self._cfg.enabled)

    def _now(self) -> int:
        return int(self._clock())

    def _vector(self, text: str) -> tuple[list[float], str]:
        """The vector and the embedder's name. A remote embedder that cannot be reached leaves the record with no vector;
        a reindex gives it one later."""
        try:
            return self._embedder.embed(text), self._embedder.name
        except Exception:
            return [], ""

    # --- capture -----------------------------------------------------------------------------------------------

    def resolved(self, *, key: str, stage: str, asked: list[dict], how: str, text: str = "", run_id: str = "") -> list[int]:
        """The person resolved these open flags: keep what they did. Their own flags are not resolutions. `how` is one of
        rules.HOWS; a setting changed since the flag was raised makes it a "setting" record, with the answer kept too."""
        if not self.on:
            return []
        history = self._history(key)
        mine = [f for f in asked if f.get("actor") != "user"]
        if not mine:
            return []
        flags = rules.flags_in(history)
        made = []
        for f in mine:
            raised = next((x for x in reversed(flags) if x["flag"] == f["flag"] and x["reason"] == f["reason"]), None)
            card = f.get("card") or (raised or {}).get("card")
            since = (raised or {}).get("at", 0)
            changes = self._setting_changes(since) if since else []
            kind = card["kind"] if card else ("stuck" if f["flag"] == "blocked" else "question")
            summary = card["summary"] if card else f["reason"]
            chose = bool(card) and text.strip() in (card.get("options") or []) and how == "answered"
            done = "setting" if changes else ("chose" if chose else how)
            record = rules.make(
                kind=kind, role=f["actor"], stage=stage, repo=self._repo, summary=summary, ask=(card or {}).get("ask", ""),
                evidence=(card or {}).get("detail", ""), run_id=run_id, how=done, text=text, settings=changes, ticket=key,
                at=self._now(), extra=self._cfg.redact)
            record["flag"] = f["flag"]
            vector, name = self._vector(rules.search_text(record["summary"], record["ask"], record["evidence"]))
            made.append(self._store.add(record, vector, name))
            self._note_the_fix(card, record)
        self._store.delete_many(rules.trim(self._store.rows(), self._cfg.max_records))
        return made

    def _note_the_fix(self, card: dict | None, record: dict) -> None:
        """A person's answer to a flag about an app (it would not start, a login, Docker, a variable) is also written in that
        app's note, so the next run and the next agent start from it. What was said is already redacted in the record."""
        app = (card or {}).get("app", "")
        said = (record.get("text") or "").strip()
        if not (self._notes and app and said and record.get("how") in ("answered", "chose", "reran", "setting")):
            return
        try:
            note = self._notes.get(self._note_repo, app)
            if note is None:
                return  # the scout has not written a note for this app: there is nothing to add to
            seen = {"kind": "person_fix", "name": record["summary"][:80], "line": record["summary"][:300], "fix": said[:300],
                    "at": self._now()}
            kept = [e for e in note.get("known_errors", []) if (e.get("kind"), e.get("name")) != (seen["kind"], seen["name"])]
            self._notes.put(self._note_repo, app, {**note, "known_errors": [*kept, seen][-20:]})
        except Exception:
            return  # an extra: it never fails what the person was doing

    # --- scoring -----------------------------------------------------------------------------------------------

    def rescore(self) -> int:
        """Score what is not settled from what each ticket did since. Returns how many verdicts changed."""
        if not self.on:
            return 0
        changed = 0
        now = self._now()
        for r in self._store.open_for_scoring(now - 14 * 86400):
            if r["ticket"].startswith("resolve:"):  # a fix Pokepod ran for a check: its verdict is the re-check, never a ticket's history
                continue
            try:
                seen = rules.facts(self._history(r["ticket"]), stage=r["stage"], fingerprint_=r["fingerprint"], at=r["at"],
                                   runs_started=self._runs(r["ticket"]))
            except Exception:
                continue
            verdict, why = rules.score(runs_needed=self._cfg.rescore_runs, **seen)
            if verdict == "unknown" and r["verdict"] != "unknown":
                continue  # a verdict earned from something that happened is not undone because nothing new has
            if (verdict, why) != (r["verdict"], r["why"]):
                self._store.set_verdict(r["id"], verdict, why, now)
                changed += verdict != r["verdict"]
        return changed

    def tried_and_failed(self, record_id: int, key: str) -> bool:
        """An agent says it tried this fix and it did not work."""
        if not self.on or self._store.get(record_id) is None:
            return False
        self._store.set_verdict(record_id, "did_not_work", f"an agent tried it on {key} and it did not work", self._now())
        return True

    # --- fixes Pokepod ran for a failed setup step or check (the resolution flow) ----------------------------------------

    def resolutions(self, check: str, text: str) -> list[dict]:
        """Earlier fixes for this check and failure words: what was run, and whether the re-check passed. Empty with memory off."""
        if not self.on:
            return []
        want = rules.fingerprint("stuck", "resolver", f"{check}: {text}")
        return [r for r in self._store.rows() if r["ticket"].startswith("resolve:") and r["fingerprint"] == want]

    def record_resolution(self, record: dict) -> int:
        """Keep a fix Pokepod ran on the person's press, scored by the re-check straight away. With memory off nothing is kept."""
        if not self.on:
            return 0
        vector, name = self._vector(rules.search_text(record["summary"], "", ""))
        return self._store.add(record, vector, name)

    # --- finding -----------------------------------------------------------------------------------------------

    def _ranked(self, query: str, limit: int) -> list[dict]:
        vector = self._vector(query)[0]
        if not vector:
            return []
        return rules.rank(vector, self._store.rows(True, embedder=self._embedder.name), repo=self._repo, now=self._now(),
                          limit=limit, stale_days=self._cfg.stale_days, changed=self._last_changed())

    def find(self, query: str) -> dict:
        """What `find_past_fixes` returns to an agent: up to five matches as data, or that memory is off."""
        if not self.on:
            return {"memory": "off", "message": "memory is off"}
        if not str(query).strip():
            raise ValueError("say what the situation is: find_past_fixes needs a query")
        self.rescore()  # verdicts as of now
        return rules.for_agent(self._ranked(str(query)[:1000], 5), self._now())

    def seen_before(self, *, summary: str, ask: str = "", evidence: str = "") -> list[dict]:
        """For a flag card: up to two earlier fixes, with their record and any setting that can be applied."""
        if not self.on:
            return []
        out = []
        for m in self._ranked(rules.search_text(summary, ask, evidence), 2):
            out.append({**m, "did": rules.did(m), "age": rules.age_words(m["at"], self._now()),
                        "apply": rules.applicable(m)})
        return out

    # --- the Memory page ---------------------------------------------------------------------------------------

    def status(self) -> dict:
        rows = self._store.rows()
        counts = rules.tally(rows)
        return {"on": self.on, "records": len(rows), "worked": counts["worked"], "failed": counts["failed"],
                "unknown": counts["unknown"], "embedder": self._embedder.name, "remote": self._embedder.remote,
                "bytes": self._store.size_bytes(), "cap": self._cfg.max_records,
                "other_embedder": sum(1 for r in rows if r["embedder"] != self._embedder.name)}

    def listing(self, search: str = "", verdict: str = "") -> list[dict]:
        rows = [r for r in self._store.rows(True) if not verdict or r["verdict"] == verdict]
        for r in rows:
            r["age"] = rules.age_words(r["at"], self._now())
        if search.strip():
            query = self._vector(search)[0]
            rows = sorted(rows, key=lambda r: -rules.cosine(query, r["vector"]))
            rows = [r for r in rows if rules.cosine(query, r["vector"]) >= rules.MIN_SIMILARITY]
        return [{k: v for k, v in r.items() if k != "vector"} for r in rows]

    def record(self, record_id: int) -> dict | None:
        r = self._store.get(record_id)
        if r is None:
            return None
        group = [x for x in self._store.rows() if x["fingerprint"] == r["fingerprint"] and x["fix_key"] == r["fix_key"]]
        r["counts"], r["record"] = rules.tally(group), rules.record_says(rules.tally(group))
        r["age"], r["did"] = rules.age_words(r["at"], self._now()), rules.did(r)
        r["apply"] = rules.applicable(r)
        return r

    def edit_summary(self, record_id: int, summary: str) -> bool:
        r = self._store.get(record_id)
        summary = rules.said(summary, self._cfg.redact)[:300].strip()
        if r is None or not summary:
            return False
        vector, name = self._vector(rules.search_text(summary, r["ask"], r["evidence"]))
        self._store.set_summary(record_id, summary, vector, name)
        return True

    def do_not_suggest(self, record_id: int, on: bool = True) -> None:
        self._store.set_no_suggest(record_id, on)

    def delete(self, record_id: int) -> bool:
        return self._store.delete(record_id)

    def delete_all(self) -> int:
        return self._store.delete_all()

    def export(self) -> str:
        """Every record as JSON, without the vectors."""
        return json.dumps(self._store.rows(), indent=2, sort_keys=True)

    def reindex(self) -> int:
        """Give every record a vector from the embedder in use now."""
        done = 0
        for r in self._store.rows():
            vector, name = self._vector(rules.search_text(r["summary"], r["ask"], r["evidence"]))
            if vector:
                self._store.set_vector(r["id"], vector, name)
                done += 1
        return done
