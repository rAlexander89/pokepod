"""What a reinstall removes and keeps, decided from facts: pure."""
from pokepod.domain.workspace import reinstall as r


def item(group, path, size=10):
    return r.Item(group, path, size)


FOUND = r.Found(items=(
    item(r.SETTINGS, "/h/workflow.json"), item(r.DATA, "/h/pokepod.sqlite", 4096), item(r.SESSIONS, "/h/sessions"),
    item(r.RUNS, "/h/runs/scout"), item(r.WORKTREES, "/h/runs/worktrees/T-1"), item(r.BACKUPS, "/h/reinstall-backups"),
    item(r.OTHER, "/h/runs/notes-i-made")),
    trees=(r.Tree("/h/runs/worktrees/T-1", ""),))


def removed(plan):
    return {i.path for i in plan.remove}


def test_by_default_it_removes_what_pokepod_made_but_not_checkouts_backups_or_other_files():
    plan = r.build(FOUND)
    assert removed(plan) == {"/h/workflow.json", "/h/pokepod.sqlite", "/h/sessions", "/h/runs/scout"}
    assert {i.group for i in plan.keep} == {r.WORKTREES, r.BACKUPS, r.OTHER}


def test_each_keep_option_keeps_its_group():
    assert "/h/workflow.json" not in removed(r.build(FOUND, keep=frozenset({"settings"})))
    assert "/h/sessions" not in removed(r.build(FOUND, keep=frozenset({"sessions"})))
    memory = r.build(FOUND, keep=frozenset({"memory"}))
    assert memory.keep_memory and "/h/pokepod.sqlite" in removed(memory)  # the file goes; its memory rows are carried over


def test_worktrees_go_only_when_asked_and_a_dirty_one_blocks_unless_forced():
    assert "/h/runs/worktrees/T-1" in removed(r.build(FOUND, worktrees=True))
    dirty = r.Found(items=FOUND.items, trees=(r.Tree("/h/runs/worktrees/T-1", "has 2 changed file(s) not committed"),))
    blocked = r.build(dirty, worktrees=True)
    assert not blocked.ok and "not committed" in blocked.blocked[0]
    assert r.build(dirty, worktrees=True, force=True).ok
    assert r.build(dirty).ok  # not asked to remove checkouts: their state does not matter


def test_something_still_running_blocks():
    plan = r.build(r.Found(items=FOUND.items, running=("an app is running",)))
    assert not plan.ok and plan.blocked == ("an app is running",)


def test_a_folder_that_is_or_holds_the_persons_repository_is_never_removed():
    found = r.Found(items=(item(r.RUNS, "/home/me/code/api"), item(r.RUNS, "/home/me/code")), protected=("/home/me/code/api",))
    plan = r.build(found)
    assert not plan.remove and len(plan.notes) == 2


def test_the_dry_run_says_what_goes_what_stays_and_what_is_never_touched():
    text = "\n".join(r.lines(r.build(FOUND)))
    assert "Would remove:" in text and "Would keep:" in text and "/h/pokepod.sqlite" in text
    assert "Never touched: your repositories" in text and "Claude Code" in text
    assert "A backup" in text and "No backup" in "\n".join(r.lines(r.build(FOUND), backup=False))


def test_sizes_read_plainly():
    assert r.size_text(12) == "12 B" and r.size_text(2048) == "2.0 KB"
