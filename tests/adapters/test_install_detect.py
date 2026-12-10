"""Which install this is, whether it is safe to move, and running the commands that move it. Fake pip record and fake git."""
import importlib.metadata
import json
import subprocess
from types import SimpleNamespace

from pokepod.adapters.workspace.install import SystemInstall
from pokepod.domain.workspace import update_plan as plans


class Dist:
    def __init__(self, text):
        self._text = text

    def read_text(self, name):
        assert name == "direct_url.json"
        return self._text


def dist_for(root, editable=True):
    return lambda name: Dist(json.dumps({"url": f"file://{root}", "dir_info": {"editable": editable}}))


def git(answers):
    """A fake subprocess.run: answers by the git sub-command; everything else exits 0 with nothing."""
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        key = " ".join(argv[3:]) if argv[0] == "git" else " ".join(argv)
        for needle, (code, out) in answers.items():
            if key.startswith(needle):
                return SimpleNamespace(returncode=code, stdout=out, stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    run.calls = calls
    return run


CLEAN = {"status": (0, ""), "symbolic-ref": (0, "main"), "remote get-url": (0, "https://github.com/rAlexander89/pokepod.git")}


def checkout(tmp_path):
    root = tmp_path / "pokepod"
    (root / ".git").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "pokepod"\n')
    return root


def test_an_editable_pip_install_from_a_clean_checkout_is_supported(tmp_path):
    root = checkout(tmp_path)
    info = SystemInstall(run=git(CLEAN), python="/venv/bin/python", prefix="/venv", dist=dist_for(root)).detect()
    assert info.kind == plans.EDITABLE and info.root == str(root) and info.editable and not info.dirty
    assert info.ref == "main" and info.remote_ok and info.python == "/venv/bin/python"


def test_changed_tracked_files_make_it_dirty_and_a_detached_head_names_the_tag_or_commit(tmp_path):
    root = checkout(tmp_path)
    answers = {**CLEAN, "status": (0, " M src/x.py\n"), "symbolic-ref": (1, ""), "describe": (0, "v0.1.0a1")}
    info = SystemInstall(run=git(answers), prefix="/venv", dist=dist_for(root)).detect()
    assert info.dirty and info.ref == "v0.1.0a1"
    answers = {**CLEAN, "symbolic-ref": (1, ""), "describe": (128, ""), "rev-parse": (0, "abc1234")}
    assert SystemInstall(run=git(answers), prefix="/venv", dist=dist_for(root)).detect().ref == "abc1234"


def test_pipx_and_uv_tool_installs_are_told_apart_by_where_they_live(tmp_path):
    root = checkout(tmp_path)
    which = lambda name: f"/bin/{name}"  # noqa: E731
    pipx = SystemInstall(run=git(CLEAN), prefix="/home/u/.local/pipx/venvs/pokepod", dist=dist_for(root, editable=False), which=which).detect()
    assert pipx.kind == plans.PIPX and not pipx.editable
    uv = SystemInstall(run=git(CLEAN), prefix="/home/u/.local/share/uv/tools/pokepod", dist=dist_for(root), which=which).detect()
    assert uv.kind == plans.UV_TOOL and uv.uv == "/bin/uv"


def test_a_tool_that_is_needed_but_missing_makes_it_unsupported_with_the_reason(tmp_path):
    root = checkout(tmp_path)
    info = SystemInstall(run=git(CLEAN), prefix="/home/u/.local/pipx/venvs/pokepod", dist=dist_for(root), which=lambda n: None).detect()
    assert info.kind == plans.UNSUPPORTED and "pipx is not on PATH" in info.why


def test_an_origin_that_is_not_pokepod_is_noted(tmp_path):
    root = checkout(tmp_path)
    info = SystemInstall(run=git({**CLEAN, "remote get-url": (0, "https://example.com/fork.git")}), prefix="/venv", dist=dist_for(root)).detect()
    assert info.kind == plans.EDITABLE and not info.remote_ok


def test_an_install_with_no_checkout_is_unsupported_and_says_why(tmp_path):
    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)
    info = SystemInstall(run=git(CLEAN), prefix="/venv", dist=missing, source_file=str(tmp_path / "site-packages" / "pokepod" / "x.py")).detect()
    assert info.kind == plans.UNSUPPORTED and "not installed from a git checkout" in info.why


def test_a_clone_that_was_never_installed_is_found_above_the_source_file(tmp_path):
    root = checkout(tmp_path)
    (root / "src" / "pokepod").mkdir(parents=True)
    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)
    info = SystemInstall(run=git(CLEAN), prefix="/venv", dist=missing, source_file=str(root / "src" / "pokepod" / "x.py")).detect()
    assert info.kind == plans.EDITABLE and info.root == str(root.resolve())


def test_git_that_cannot_run_is_unsupported_not_a_crash(tmp_path):
    root = checkout(tmp_path)
    def broken(argv, **kw):
        raise FileNotFoundError("git")
    info = SystemInstall(run=broken, prefix="/venv", dist=dist_for(root)).detect()
    assert info.kind == plans.UNSUPPORTED and "git could not be run" in info.why


def test_run_returns_the_exit_status_and_output_and_never_raises_for_a_command_that_fails(tmp_path):
    ok = SystemInstall(run=lambda argv, **kw: SimpleNamespace(returncode=3, stdout="out\n", stderr="err\n"))
    assert ok.run(("x",)) == (3, "out\nerr\n")
    def missing(argv, **kw):
        raise FileNotFoundError()
    assert SystemInstall(run=missing).run(("nope", "x")) == (127, "nope: command not found")
    def slow(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)
    code, said = SystemInstall(run=slow).run(("pip", "install"))
    assert code == 124 and "did not finish" in said


def test_the_changelog_is_read_from_the_checkout_and_is_empty_when_missing(tmp_path):
    (tmp_path / "CHANGELOG.md").write_text("## [1.0.0] - x\n- a\n")
    assert "1.0.0" in SystemInstall().changelog(str(tmp_path)) and SystemInstall().changelog(str(tmp_path / "none")) == ""
