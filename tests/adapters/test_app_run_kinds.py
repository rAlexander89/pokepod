"""The checks that run on this machine for the other kinds of app, and the Node version under a manager. Fake runs only."""
import subprocess

from pokepod.adapters.env import node_runner
from pokepod.adapters.env.prereqs import Probe


def fake(table):
    """A run function that answers by the program: {program: (code, stdout)}; a program not in the table is not installed."""
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw.get("cwd")))
        key = argv[0]
        if key == "bash":
            key = "nvm"
        if key not in table:
            raise FileNotFoundError(key)
        code, out = table[key]
        return subprocess.CompletedProcess(argv, code, out, "")
    run.calls = calls
    return run


def probe(tmp_path, table, which=(), environ=None):
    return Probe(str(tmp_path), "", run=fake(table), environ=environ or {}, which=lambda n: f"/bin/{n}" if n in which else None,
                 nvm_dirs=())  # never the real machine's nvm


def test_a_tool_is_present_when_it_is_on_the_path(tmp_path):
    p = probe(tmp_path, {}, which=("go",))
    assert p.tool_present("go") and not p.tool_present("foreman") and not p.tool_present("go; rm")


def test_build_folders_exist_when_they_hold_something_and_stay_inside_the_repo(tmp_path):
    (tmp_path / "packages/ui/dist").mkdir(parents=True)
    p = probe(tmp_path, {})
    assert not p.outputs_exist(["packages/ui/dist"])  # an empty folder is not a build
    (tmp_path / "packages/ui/dist/index.js").write_text("x")
    assert p.outputs_exist(["packages/ui/dist"]) and not p.outputs_exist(["packages/ui/dist", "packages/x/dist"])
    assert p.outputs_exist(["packages/ui/dist", "packages/x/dist"], any_of=True)
    assert not p.outputs_exist(["../outside"]) and not p.outputs_exist([])


def test_python_imports_are_asked_of_the_interpreter_in_the_apps_folder(tmp_path):
    p = probe(tmp_path, {"python3": (0, "")})
    assert p.python_imports("python3", "fastapi") is True
    assert p.python_imports("python3; x", "fastapi") is None and p.python_imports("python3", "a b") is None
    assert probe(tmp_path, {"python3": (1, "")}).python_imports("python3", "fastapi") is False
    assert probe(tmp_path, {}).python_imports("python3", "fastapi") is None  # no such interpreter


def test_the_plan_names_a_manager_that_has_the_version_before_one_that_does_not(tmp_path):
    table = {"fnm": (0, "* v18.19.0 default\n"), "volta": (0, "runtime node@20.11.1 (default)\n")}
    plan = probe(tmp_path, table, which=("fnm", "volta")).node_plan("20", ".nvmrc")
    assert plan == {"manager": "volta", "version": "20", "installed": True, "install": "volta install node@20", "script": ""}


def test_with_no_manager_that_has_it_the_plan_gives_the_install_command_of_the_first_that_is_here(tmp_path):
    plan = probe(tmp_path, {"fnm": (0, "v18.19.0\n")}, which=("fnm",)).node_plan("^20.11.0", ".nvmrc")
    assert plan["manager"] == "fnm" and plan["installed"] is False and plan["install"] == "fnm install 20.11.0"
    assert probe(tmp_path, {}, which=()).node_plan("20", ".nvmrc") is None
    assert probe(tmp_path, {"fnm": (0, "")}, which=("fnm",)).node_plan("lts/*", "") is None


def test_nvm_is_found_by_its_script_and_asked_through_bash(tmp_path):
    nvm = tmp_path / ".nvm"
    nvm.mkdir()
    (nvm / "nvm.sh").write_text("")
    p = probe(tmp_path, {"nvm": (0, "->     v20.11.1\n")}, environ={"NVM_DIR": str(nvm)})
    plan = p.node_plan("20", ".nvmrc")
    assert plan["manager"] == "nvm" and plan["installed"] and plan["script"] == str(nvm / "nvm.sh")


# --- the wrapper ----------------------------------------------------------------------------------------------------

class Fixed:
    def __init__(self, have, plan):
        self.have, self.plan = have, plan

    def node_version(self):
        return self.have

    def node_plan(self, spec, source=""):
        return self.plan


def repo_with(tmp_path, nvmrc="20\n"):
    (tmp_path / ".nvmrc").write_text(nvmrc)
    return tmp_path


def test_a_node_app_on_the_wrong_node_runs_under_the_manager_that_has_the_right_one(tmp_path):
    plan = {"manager": "fnm", "version": "20", "installed": True, "install": "fnm install 20", "script": ""}
    out = node_runner.wrap("pnpm --filter x run dev --port 4000", repo_with(tmp_path), probe=Fixed("v18.19.0", plan))
    assert out == "fnm exec --using=20 sh -c 'pnpm --filter x run dev --port 4000'"


def test_nothing_changes_when_the_machines_node_already_meets_the_repo_or_it_cannot_be_told(tmp_path):
    plan = {"manager": "fnm", "version": "20", "installed": True, "install": "", "script": ""}
    repo = repo_with(tmp_path)
    assert node_runner.wrap("pnpm dev", repo, probe=Fixed("v20.1.0", plan)) == "pnpm dev"
    assert node_runner.wrap("pnpm dev", repo, probe=Fixed("", plan)) == "pnpm dev"
    assert node_runner.wrap("pnpm dev", repo_with(tmp_path, "lts/*\n"), probe=Fixed("v18.1.0", plan)) == "pnpm dev"


def test_nothing_is_installed_for_a_version_the_manager_lacks_and_a_non_node_app_is_never_wrapped(tmp_path):
    lacking = {"manager": "fnm", "version": "20", "installed": False, "install": "fnm install 20", "script": ""}
    assert node_runner.wrap("pnpm dev", repo_with(tmp_path), probe=Fixed("v18.1.0", lacking)) == "pnpm dev"
    assert node_runner.wrap("python3 -m uvicorn main:app", repo_with(tmp_path), probe=Fixed("v18.1.0", lacking)) == "python3 -m uvicorn main:app"
    assert node_runner.wrap("pnpm dev", tmp_path / "no-such", probe=Fixed("v18.1.0", lacking)) == "pnpm dev"


def test_the_apps_own_folder_is_read_before_the_repo_root(tmp_path):
    (tmp_path / "apps/web").mkdir(parents=True)
    (tmp_path / "apps/web/.nvmrc").write_text("22\n")
    (tmp_path / ".nvmrc").write_text("18\n")
    seen = {}

    class P(Fixed):
        def node_plan(self, spec, source=""):
            seen["spec"], seen["source"] = spec, source
            return None

    node_runner.wrap("pnpm dev", tmp_path, "apps/web", probe=P("v16.0.0", None))
    assert seen == {"spec": "22", "source": "apps/web/.nvmrc"}
