"""Reading a run's files: only whole lines while it is being written, a bounded window on a big file, no way out of the
runs directory."""
import os

import pytest

from pokepod.adapters.runner.output_files import RunOutputFiles


def _run(tmp_path, text=b"", key="ABC-1", run="dev-1000", name="output.jsonl"):
    folder = tmp_path / "runs" / key / run
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(text)
    return RunOutputFiles(tmp_path), folder


def _texts(page):
    return [line for _, line in page.lines]


def test_runs_are_listed_per_ticket_newest_first(tmp_path):
    files, _ = _run(tmp_path, run="dev-1000")
    _run(tmp_path, run="pr_review-2000")
    _run(tmp_path, key="ABC-2", run="qa-3000")
    (tmp_path / "runs" / "ABC-1" / "not a run").mkdir()
    assert [(r.run_id, r.role, r.started_at) for r in files.runs("ABC-1")] == [
        ("pr_review-2000", "pr_review", 2000), ("dev-1000", "dev", 1000)]
    assert files.runs("ABC-9") == []


def test_a_partial_last_line_waits_until_it_is_whole(tmp_path):
    files, folder = _run(tmp_path, b'one\ntwo\n{"half')
    page = files.read("ABC-1", "dev-1000")
    assert _texts(page) == ["one", "two"] and page.end == 8
    assert _texts(files.read("ABC-1", "dev-1000", after=8)) == []
    with (folder / "output.jsonl").open("ab") as f:
        f.write(b'":1}\nthree\n')
    page = files.read("ABC-1", "dev-1000", after=8)
    assert _texts(page) == ['{"half":1}', "three"] and not page.more and [at for at, _ in page.lines] == [8, 19]


def test_a_finished_run_shows_its_last_line_even_without_a_newline(tmp_path):
    files, _ = _run(tmp_path, b"one\ntwo")
    assert _texts(files.read("ABC-1", "dev-1000", finished=True)) == ["one", "two"]
    assert _texts(files.read("ABC-1", "dev-1000", after=4, finished=True)) == ["two"]


def test_only_the_last_lines_are_read_and_earlier_ones_load_on_request(tmp_path):
    files, _ = _run(tmp_path, "".join(f"line {i}\n" for i in range(100)).encode())
    last = files.read("ABC-1", "dev-1000", max_lines=10)
    assert _texts(last) == [f"line {i}" for i in range(90, 100)] and last.start > 0
    earlier = files.read("ABC-1", "dev-1000", before=last.start, max_lines=10)
    assert _texts(earlier) == [f"line {i}" for i in range(80, 90)] and earlier.end == last.start


def test_a_byte_window_never_starts_in_the_middle_of_a_line(tmp_path):
    files, _ = _run(tmp_path, b"aaaaaaaaaa\nbbbbbbbbbb\ncccccccccc\n")
    page = files.read("ABC-1", "dev-1000", max_bytes=25)
    assert _texts(page) == ["bbbbbbbbbb", "cccccccccc"] and page.start == 11
    assert _texts(files.read("ABC-1", "dev-1000", before=11, max_bytes=25)) == ["aaaaaaaaaa"]
    forward = files.read("ABC-1", "dev-1000", after=0, max_bytes=25)
    assert _texts(forward) == ["aaaaaaaaaa", "bbbbbbbbbb"] and forward.more


def test_a_line_longer_than_the_window_is_skipped_not_loaded(tmp_path):
    files, _ = _run(tmp_path, b"a\n" + b"x" * 500 + b"\nz\n")
    assert _texts(files.read("ABC-1", "dev-1000", after=2, max_bytes=100)) == [None]
    assert _texts(files.read("ABC-1", "dev-1000", after=503, max_bytes=100)) == ["z"]
    back = files.read("ABC-1", "dev-1000", before=503, max_bytes=100)
    assert _texts(back) == [None] and back.start == 2
    files, _ = _run(tmp_path, b"a\n" + b"x" * 500, run="dev-2000")  # still being written: wait
    page = files.read("ABC-1", "dev-2000", after=2, max_bytes=100)
    assert page.lines == [] and page.end == 2 and not page.more


def test_a_50_mb_file_is_read_in_a_small_window(tmp_path):
    files, folder = _run(tmp_path)
    with (folder / "output.jsonl").open("wb") as f:
        for _ in range(50):
            f.write((b"y" * 1023 + b"\n") * 1024)
    page = files.read("ABC-1", "dev-1000")
    assert len(page.lines) <= 2000 and sum(len(t) for t in _texts(page)) < 1_100_000
    assert page.end == 50 * 1024 * 1024 and page.start > 48 * 1024 * 1024


@pytest.mark.parametrize("key,run,name", [
    ("..", "dev-1000", "output.jsonl"), ("ABC-1/..", "dev-1000", "output.jsonl"), ("ABC-1", "..", "output.jsonl"),
    ("ABC-1", "../ABC-2/dev-1000", "output.jsonl"), ("ABC-1", "dev-1000/..", "output.jsonl"), ("ABC-1", "/etc", "output.jsonl"),
    ("ABC-1", "dev-1000", "gateway.json"), ("ABC-1", "dev-1000", "../../../secret"), ("ABC-1", "dev-1000\x00", "output.jsonl")])
def test_nothing_outside_a_run_s_own_two_files_can_be_read(tmp_path, key, run, name):
    files, folder = _run(tmp_path, b"ok\n")
    (folder / "gateway.json").write_text("{}")
    (tmp_path / "secret").write_text("no")
    assert files.read(key, run, name=name) is None and files.path(key, run, name) is None


def test_a_symlink_that_leaves_the_run_folder_is_refused(tmp_path):
    files, folder = _run(tmp_path, b"ok\n")
    (tmp_path / "secret").write_text("no")
    (folder / "stderr.log").symlink_to(tmp_path / "secret")
    assert files.path("ABC-1", "dev-1000", "stderr.log") is None
    os.symlink(tmp_path, tmp_path / "runs" / "ABC-1" / "qa-5")
    assert files.path("ABC-1", "qa-5", "output.jsonl") is None and "qa-5" not in [r.run_id for r in files.runs("ABC-1")]
