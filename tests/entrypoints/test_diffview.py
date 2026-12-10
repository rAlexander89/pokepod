"""The diff parser and the diff page's view model: no browser."""
import re

from pokepod.entrypoints.web import diffview
from pokepod.entrypoints.web.viewmodels.diff import CAP, DiffViewModel

SEVERAL = """diff --git a/app.py b/app.py
index 1111111..2222222 100644
--- a/app.py
+++ b/app.py
@@ -1,4 +1,5 @@ import os
 one
-two
+TWO
+two and a half
 three
 four
@@ -20,3 +21,2 @@ def late():
 twenty
-twenty-one
 twenty-two
"""
RENAME = """diff --git a/old/name.txt b/new/name.txt
similarity index 100%
rename from old/name.txt
rename to new/name.txt
diff --git a/a.txt b/b.txt
similarity index 90%
rename from a.txt
rename to b.txt
index 1..2 100644
--- a/a.txt
+++ b/b.txt
@@ -1,2 +1,2 @@
 keep
-before
+after
"""
DELETED = """diff --git a/gone.txt b/gone.txt
deleted file mode 100644
index 3333333..0000000
--- a/gone.txt
+++ /dev/null
@@ -1,3 +0,0 @@
-a
-b
-c
"""
NEW = """diff --git a/fresh.txt b/fresh.txt
new file mode 100644
index 0000000..4444444
--- /dev/null
+++ b/fresh.txt
@@ -0,0 +1,2 @@
+hello
+world
"""
BINARY = """diff --git a/logo.png b/logo.png
new file mode 100644
index 0000000..5555555
Binary files /dev/null and b/logo.png differ
"""
NONL = """diff --git a/x b/x
index 1..2 100644
--- a/x
+++ b/x
@@ -1 +1 @@
-old
\\ No newline at end of file
+new
\\ No newline at end of file
"""


def numbers(hunk):
    return [(l.kind, l.old, l.new) for l in hunk.lines]


def test_several_hunks_keep_the_real_line_numbers():
    f = diffview.parse(SEVERAL).files[0]
    assert (f.adds, f.dels) == (2, 2) and len(f.hunks) == 2
    first, second = f.hunks
    assert first.context == "import os" and second.context == "def late():"
    assert numbers(first) == [("ctx", 1, 1), ("del", 2, None), ("add", None, 2), ("add", None, 3), ("ctx", 3, 4), ("ctx", 4, 5)]
    assert numbers(second) == [("ctx", 20, 21), ("del", 21, None), ("ctx", 22, 22)]
    assert [l.marker for l in first.lines] == [" ", "-", "+", "+", " ", " "]


def test_a_rename_shows_old_to_new_and_a_pure_rename_has_a_note():
    pure, edited = diffview.parse(RENAME).files
    assert pure.title == "old/name.txt -> new/name.txt" and pure.pure_rename and "Renamed" in pure.note and not pure.hunks
    assert edited.title == "a.txt -> b.txt" and (edited.adds, edited.dels) == (1, 1) and edited.note == ""


def test_a_deletion_only_file():
    f = diffview.parse(DELETED).files[0]
    assert f.status == "deleted" and f.deleted_only and (f.adds, f.dels) == (0, 3)
    assert numbers(f.hunks[0]) == [("del", 1, None), ("del", 2, None), ("del", 3, None)]


def test_a_new_file():
    f = diffview.parse(NEW).files[0]
    assert f.status == "added" and not f.deleted_only and (f.adds, f.dels) == (2, 0)
    assert numbers(f.hunks[0]) == [("add", None, 1), ("add", None, 2)]


def test_a_binary_file_is_a_note_not_a_hunk():
    f = diffview.parse(BINARY).files[0]
    assert f.binary and not f.hunks and "Binary" in f.note and f.path == "logo.png"


def test_the_no_newline_marker_belongs_to_the_line_before_it():
    f = diffview.parse(NONL).files[0]
    assert [(l.kind, l.no_newline) for l in f.hunks[0].lines] == [("del", True), ("add", True)]


def test_totals_add_up_over_files():
    d = diffview.parse(SEVERAL + RENAME + DELETED + NEW + BINARY)
    assert len(d.files) == 6 and (d.adds, d.dels) == (2 + 1 + 2, 2 + 1 + 3)


def test_paired_lines_get_word_spans():
    h = diffview.parse("diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-let total = price * 2\n+let total = price * 3\n").files[0].hunks[0]
    diffview.mark_words(h)
    gone, came = h.lines
    assert [t for t, ch in gone.words if ch] == ["2"] and [t for t, ch in came.words if ch] == ["3"]
    assert "".join(t for t, _ in came.words) == came.text


def test_unrelated_lines_are_not_highlighted_word_by_word():
    h = diffview.parse("diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-alpha beta\n+gamma delta epsilon\n").files[0].hunks[0]
    diffview.mark_words(h)
    assert h.lines[0].words is None


def test_side_by_side_puts_a_removed_run_beside_the_added_lines():
    h = diffview.parse(SEVERAL).files[0].hunks[0]
    rows = diffview.split_rows(h)
    assert [(l and l.text, r and r.text) for l, r in rows] == [
        ("one", "one"), ("two", "TWO"), (None, "two and a half"), ("three", "three"), ("four", "four")]


def test_html_in_a_diff_is_escaped_on_the_page():
    text = "diff --git a/<b>x.html b/<b>x.html\n--- a/<b>x.html\n+++ b/<b>x.html\n@@ -1 +1 @@\n-<script>alert(1)</script>\n+<script>alert(2)</script>\n"
    for mode in ("unified", "split"):
        html = render(DiffViewModel.from_text("K-1", text, mode))
        assert "<script>alert" not in html and "&lt;script&gt;alert" in html and "&lt;b&gt;x.html" in html


def render(vm):
    from pokepod.entrypoints.web.rendering import templates
    return templates.get_template(vm.template).render(**vm.bindings())


def big(files=1, lines=20000):
    out = []
    for n in range(files):
        out.append(f"diff --git a/f{n}.txt b/f{n}.txt\n--- a/f{n}.txt\n+++ b/f{n}.txt\n@@ -1,{lines} +1,{lines} @@\n")
        out.append("".join(f"-old line {i}\n+new line {i}\n" for i in range(lines // 2)))
        out.append("".join(f" same {i}\n" for i in range(lines // 2, lines)))
    return "".join(out)


def test_a_20000_line_diff_is_capped_and_each_file_can_be_shown():
    text = big(files=2, lines=20000)
    vm = DiffViewModel.from_text("K-1", text)
    assert vm.held == 2 and all(not v.rendered for v in vm.files)
    html = render(vm)
    assert len(html) < 200_000 and "Show this file" in html and "2 files changed" in html
    assert vm.files[0].show_href.endswith("#f0") and "show=0" in vm.files[0].show_href
    shown = DiffViewModel.from_text("K-1", text, show=[0])
    assert shown.files[0].rendered and not shown.files[1].rendered


def test_small_files_fit_under_the_cap_and_a_big_one_waits():
    small = big(files=1, lines=200)
    d = DiffViewModel.from_text("K-1", small + big(files=1, lines=CAP * 2).replace("f0.txt", "huge.txt"))
    assert d.files[0].rendered and not d.files[1].rendered and d.held == 1


def test_a_deleted_only_file_starts_collapsed_and_others_open():
    vm = DiffViewModel.from_text("K-1", DELETED + NEW)
    assert [v.open for v in vm.files] == [False, True]
    html = render(vm)
    assert re.search(r'id="f0"\s+>', html) and re.search(r'id="f1"\s+open', html) and "Show 3 lines" in html


def test_the_page_has_numbers_markers_a_summary_and_hunk_separators():
    html = render(DiffViewModel.from_text("K-1", SEVERAL))
    assert "1 file changed" in html and "+2" in html and 'href="#f0"' in html
    assert re.search(r'<td class="m">-</td>', html) and re.search(r'<td class="m">\+</td>', html)
    assert "@@" not in html and "import os" in html and "Lines 1 and 1" in html


def test_unified_and_side_by_side_both_render():
    for mode in ("unified", "split"):
        vm = DiffViewModel.from_text("K-1", SEVERAL, mode)
        assert vm.mode == mode and 'class="diffv ' + mode in render(vm)
    assert DiffViewModel.from_text("K-1", SEVERAL, "nonsense").mode == "unified"


def test_no_changes_says_so():
    assert DiffViewModel.from_text("K-1", "").empty == "No changes against main."


# --- the route, over a real repo --------------------------------------------------------------------------------

def _client(tmp_path):
    import subprocess
    from fastapi.testclient import TestClient
    from tests.builders import board_over, make_repo, migrated, payload, sync, ticket
    from pokepod.adapters.config import workspace as cfgmod
    from pokepod.entrypoints.web.app import create_app
    repo = make_repo(tmp_path / "repo")

    def git(*a):
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=repo, check=True, capture_output=True)
    git("checkout", "-q", "-b", "pp-ABC-1")
    (repo / "app.txt").write_text("v2 <b>bold</b>\n")
    (repo / "new.txt").write_text("fresh\n")
    git("add", "-A")
    git("commit", "-q", "-m", "change")
    git("checkout", "-q", "main")
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1")]))
    cfg = tmp_path / "workflow.json"
    c = cfgmod.Config()
    c.add_repo("app", str(repo), remote="acme/app", forge="github")
    cfgmod.save(c, cfg)
    return TestClient(create_app(config_path=cfg, db_path=db, webhook_token="t"))


def test_the_diff_route_is_a_page_and_the_text_and_patch_stay_raw(tmp_path):
    client = _client(tmp_path)
    page = client.get("/sprints/ticket/ABC-1/diff")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert "2 files changed" in page.text and "&lt;b&gt;bold&lt;/b&gt;" in page.text and "<b>bold</b>" not in page.text
    raw = client.get("/sprints/ticket/ABC-1/diff?format=text")
    assert raw.headers["content-type"].startswith("text/plain") and raw.text.startswith("diff --git a/app.txt b/app.txt")
    assert client.get("/sprints/ticket/ABC-1/diff.patch").text == raw.text
    assert client.get("/sprints/ticket/ABC-1/diff?view=split").status_code == 200 and "diffv split" in client.get("/sprints/ticket/ABC-1/diff?view=split").text


def test_both_pull_request_panels_link_to_the_diff_with_the_commit(tmp_path):
    client = _client(tmp_path)
    card = client.get("/sprints/ticket/ABC-1/pr-card").text
    assert 'href="/sprints/ticket/ABC-1/diff"' in card and "pp-ABC-1 at commit" in card
    from pokepod.entrypoints.web.rendering import templates
    html = templates.get_template("_org_pr_card.html").render(
        key="ABC-1", url="https://h/p/1", number="1", state="open", checks="none", review="", ready=None, blockers=[], policy="",
        waiting=0, drafts=0, branch="pp-ABC-1", head="a" * 40)
    assert 'href="/sprints/ticket/ABC-1/diff"' in html and "pp-ABC-1 at commit aaaaaaaaaa" in html


# --- contrast: the colors this page defines pass WCAG AA ---------------------------------------------------------

def _luminance(hex_color):
    def lin(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast(a, b):
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _palettes():
    from pokepod.entrypoints.web.rendering import HERE
    css = (HERE / "templates" / "diff.html").read_text()
    out = {}
    for name in ("LIGHT",):
        block = css.split(f"/* COLORS-{name} */")[1].split("/* END */")[0]
        out[name] = dict(re.findall(r"--(d-[\w-]+):(#[0-9a-fA-F]{6})", block))
    return out


PAIRS = [("d-fg", "d-bg"), ("d-num", "d-num-bg"), ("d-hunk-fg", "d-hunk-bg"),
         ("d-add-fg", "d-add-bg"), ("d-add-mark", "d-add-bg"), ("d-add-fg", "d-add-num-bg"), ("d-add-fg", "d-add-word"),
         ("d-del-fg", "d-del-bg"), ("d-del-mark", "d-del-bg"), ("d-del-fg", "d-del-num-bg"), ("d-del-fg", "d-del-word"),
         ("d-add-mark", "d-bg"), ("d-del-mark", "d-bg"), ("d-add-mark", "d-num-bg"), ("d-del-mark", "d-num-bg"),
         ("d-add-mark", "d-hunk-bg")]


def test_the_diff_colors_pass_wcag_aa():
    palettes = _palettes()
    assert len(palettes["LIGHT"]) >= 15
    for name, p in palettes.items():
        for fg, bg in PAIRS:
            assert contrast(p[fg], p[bg]) >= 4.5, f"{name}: {fg} on {bg} is {contrast(p[fg], p[bg]):.2f}:1"


def test_the_diff_page_is_dressed_like_the_rest_of_the_app():
    """The app is light, with a lavender hero, stat tiles and rounded tables. The diff page uses those, not a theme of its own."""
    from pokepod.entrypoints.web.rendering import HERE
    page = (HERE / "templates" / "diff.html").read_text()
    base = (HERE / "templates" / "base.html").read_text()
    assert "prefers-color-scheme" not in page and "data-theme" not in page and "color-scheme:dark" not in page
    assert "prefers-color-scheme" not in base                     # the app itself has no dark theme to follow
    assert "--hero" in page and 'class="tiles"' in page and 'class="tile"' in page and 'class="subnav' in page
    assert "var(--shadow)" in page and "border-radius:14px" in page
    for token, value in (("--d-fg", "--fg"), ("--d-add-mark", "--ok"), ("--d-del-mark", "--bad"), ("--d-hunk-bg", "--lav")):
        used = re.search(rf"{token}:(#[0-9a-f]{{6}})", page).group(1)
        assert re.search(rf"{value}:{used}", base), f"{token} is not the app's {value}"
