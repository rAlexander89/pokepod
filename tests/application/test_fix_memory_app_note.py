"""A person's answer to a flag about an app is kept in fix memory (as for any flag) and in that app's note for the next run."""
from pokepod.adapters.persistence.sqlite.fix_memory import SqliteAppNotes
from pokepod.application.board.fix_memory import FixMemory
from pokepod.domain.board import flag_card
from pokepod.domain.board.events import TicketEvent
from pokepod.domain.workspace import scout as scout_rules
from tests.application.test_fix_memory_service import World

SECRET = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


def build(w):
    notes = SqliteAppNotes(w.store._conn)
    w.memory = FixMemory(store=w.store, embedder=w.embedder, clock=lambda: w.now, config=w.cfg, history=lambda k: w.events.get(k, []),
                         runs=lambda k: w.runs.get(k, []), repo="rcc", notes=notes, note_repo="/r")
    return notes


def app_flag(w, app="link", key="ABC-1"):
    card = flag_card.make("stuck", "link needs a live AWS login", "Run aws sso login", detail="Token is expired", who_fixes="person",
                          app=app)
    h = w.events.setdefault(key, [])
    h.append(TicketEvent(key, w.now, "qa", "flag", None, "needs-human", card["summary"]))
    h.append(TicketEvent(key, w.now, "harness", flag_card.NOTE, None, None, flag_card.encode(card)))
    return {"flag": "needs-human", "actor": "qa", "reason": card["summary"], "card": card}


def test_the_answer_is_added_to_the_apps_note_as_what_fixed_it():
    w = World()
    notes = build(w)
    notes.put("/r", "link", {**scout_rules.blank("link"), "written_at": 5, "command": "pnpm run dev"})
    w.now += 60
    w.memory.resolved(key="ABC-1", stage="ready_for_qa", asked=[app_flag(w)], how="answered", text="Ran aws sso login --profile dev-nonprod")
    errors = notes.get("/r", "link")["known_errors"]
    assert len(errors) == 1 and errors[0]["kind"] == "person_fix"
    assert "aws sso login --profile dev-nonprod" in errors[0]["fix"] and "needs a live AWS login" in errors[0]["line"]
    assert "Fix: Ran aws sso login" in scout_rules.brief(notes.get("/r", "link"))  # and the agents are told


def test_the_same_flag_answered_again_updates_the_entry_instead_of_adding_one():
    w = World()
    notes = build(w)
    notes.put("/r", "link", {**scout_rules.blank("link"), "written_at": 5})
    for text in ("first answer", "second answer"):
        w.now += 60
        w.memory.resolved(key="ABC-1", stage="ready_for_qa", asked=[app_flag(w)], how="answered", text=text)
    errors = notes.get("/r", "link")["known_errors"]
    assert [e["fix"] for e in errors] == ["second answer"]


def test_a_secret_in_the_answer_never_reaches_the_note():
    w = World()
    notes = build(w)
    notes.put("/r", "link", {**scout_rules.blank("link"), "written_at": 5})
    w.now += 60
    w.memory.resolved(key="ABC-1", stage="ready_for_qa", asked=[app_flag(w)], how="answered", text=f"set GITHUB_TOKEN={SECRET} and retry")
    assert SECRET not in str(notes.get("/r", "link"))


def test_a_flag_without_an_app_or_an_app_without_a_note_changes_no_note():
    w = World()
    notes = build(w)
    w.now += 60
    w.memory.resolved(key="ABC-1", stage="ready_for_qa", asked=[app_flag(w, app="")], how="answered", text="did it")
    w.memory.resolved(key="ABC-1", stage="ready_for_qa", asked=[app_flag(w, app="nope")], how="answered", text="did it")
    assert notes.all("/r") == []
    assert len(w.store.rows()) == 2  # but fix memory kept both, as always


def test_clearing_without_an_answer_adds_nothing_to_the_note():
    w = World()
    notes = build(w)
    notes.put("/r", "link", {**scout_rules.blank("link"), "written_at": 5})
    w.now += 60
    w.memory.resolved(key="ABC-1", stage="ready_for_qa", asked=[app_flag(w)], how="cleared")
    assert notes.get("/r", "link")["known_errors"] == []
