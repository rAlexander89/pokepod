"""Commands shown to a person run as written (issue 130): the spelling, the entry of an install, and a shell that has
nothing on PATH actually running what is shown."""
import os
import shlex
import subprocess

from pokepod.adapters.system.entry import running_entry
from pokepod.domain.workspace.commands import Entry, entry_from, shown

ENTRY = Entry(run="/opt/pk/.venv/bin/pokepod", env=(("POKEPOD_HOME", "/data/pk"),))


def test_a_command_in_backticks_a_code_tag_and_a_pre_line_are_each_spelled():
    text = ("Run `pokepod model set --enable-claude-code` now, or <code>pokepod app find</code>.\n"
            "<pre>pokepod eval run --variant base\n  pokepod eval results</pre>")
    out = shown(text, ENTRY)
    assert "`POKEPOD_HOME=/data/pk /opt/pk/.venv/bin/pokepod model set --enable-claude-code`" in out
    assert "<code>POKEPOD_HOME=/data/pk /opt/pk/.venv/bin/pokepod app find</code>" in out
    assert "POKEPOD_HOME=/data/pk /opt/pk/.venv/bin/pokepod eval run --variant base" in out
    assert "  POKEPOD_HOME=/data/pk /opt/pk/.venv/bin/pokepod eval results" in out


def test_prose_that_only_says_the_word_is_left_alone():
    text = "pokepod reads your tickets. The pokepod board is on. Ask pokepod.ai about it."
    assert shown(text, ENTRY) == text


def test_spelling_twice_changes_nothing_more():
    once = shown("`pokepod doctor`", ENTRY)
    assert shown(once, ENTRY) == once


def test_a_variable_the_text_already_names_is_the_writers_own():
    out = shown("<code>POKEPOD_HOME=… pokepod reinstall --yes</code>", ENTRY)
    assert out == "<code>POKEPOD_HOME=… /opt/pk/.venv/bin/pokepod reinstall --yes</code>"


def test_an_entry_that_is_just_the_word_changes_nothing():
    assert shown("`pokepod doctor`", Entry()) == "`pokepod doctor`"


def test_the_entry_quotes_a_path_with_a_space_and_names_only_the_variables_that_are_set():
    e = entry_from("/x/my env/bin/python", entry_script="/x/my env/bin/pokepod",
                   environ={"POKEPOD_HOME": "/data/my pk", "POKEPOD_DB": "", "HOME": "/h"})
    assert e.command("doctor") == "POKEPOD_HOME='/data/my pk' '/x/my env/bin/pokepod' doctor"
    assert entry_from("/x/py", environ={}).command("doctor") == "/x/py -m pokepod doctor"


def test_the_running_install_is_the_script_beside_its_python_not_whatever_is_on_path():
    seen = []
    e = running_entry(executable="/x/.venv/bin/python", environ={"PATH": "/usr/bin"},
                      exists=lambda p: seen.append(p) or p == "/x/.venv/bin/pokepod", which=lambda n: "/elsewhere/pokepod")
    assert e.run == "/x/.venv/bin/pokepod" and seen == ["/x/.venv/bin/pokepod"]
    other = running_entry(executable="/y/python", environ={}, exists=lambda p: False, which=lambda n: "relative/pokepod")
    assert os.path.isabs(shlex.split(other.run)[0])
    none = running_entry(executable="/y/python", environ={}, exists=lambda p: False, which=lambda n: None)
    assert none.run == "/y/python -m pokepod"


def test_a_shown_command_runs_in_a_shell_with_nothing_on_path_and_the_bare_one_does_not(tmp_path):
    """The check the issue asks for: paste what is shown into a clean shell. A stand-in `pokepod` writes what it was given."""
    bin_dir = tmp_path / "my venv" / "bin"
    bin_dir.mkdir(parents=True)
    script = bin_dir / "pokepod"
    script.write_text('#!/bin/sh\necho "ran home=$POKEPOD_HOME args=$*"\n')
    script.chmod(0o755)
    home = tmp_path / "data dir"
    entry = running_entry(executable=str(bin_dir / "python"), environ={"POKEPOD_HOME": str(home), "PATH": "/nowhere"})
    shown_text = shown("Turn it on: `pokepod model set --enable-claude-code`", entry)
    command = shown_text.split("`")[1]
    clean = {"PATH": "/nonexistent"}
    ran = subprocess.run(["/bin/sh", "-c", command], env=clean, capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip() == f"ran home={home} args=model set --enable-claude-code"
    bare = subprocess.run(["/bin/sh", "-c", "pokepod model set --enable-claude-code"], env=clean, capture_output=True, text=True)
    assert bare.returncode != 0  # what the wizard used to show
