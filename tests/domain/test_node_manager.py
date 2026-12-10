"""Running an app under the Node version the repo asks for: which version, which manager, and the fixed command shapes."""
import pytest

from pokepod.domain.workspace import app_prereqs, node_version as nv


@pytest.mark.parametrize("spec,version", [("20", "20"), ("v20.11.1", "20.11.1"), ("^20.11.0", "20.11.0"), ("~20.11", "20.11"),
                                          (">=18.0.0", "18"), ("22.x", "22"), ("20.11.x", "20.11"), ("=20", "20")])
def test_a_spec_that_names_one_version_gives_it(spec, version):
    assert nv.concrete(spec) == version


@pytest.mark.parametrize("spec", ["lts/*", "latest", "node", ">=18 <21", "18 || 20", "<20", "18 - 20", "", "*", "20; rm -rf /"])
def test_a_spec_that_names_no_one_version_gives_none(spec):
    assert nv.concrete(spec) is None


def test_the_managers_the_repos_own_files_name_are_looked_for_first():
    assert nv.manager_order("tool-versions")[:2] == ("mise", "asdf")
    assert nv.manager_order("volta")[0] == "volta"
    assert nv.manager_order("nvmrc")[:2] == ("fnm", "nvm")
    assert set(nv.manager_order()) == set(nv.MANAGERS)
    assert nv.hint_of(".tool-versions") == "tool-versions" and nv.hint_of("package.json (volta.node)") == "volta"
    assert nv.hint_of("apps/web/.nvmrc") == "nvmrc" and nv.hint_of("package.json (engines.node)") == ""


def test_what_the_person_runs_to_get_a_version_is_exact_per_manager():
    assert nv.install_command("fnm", "20") == "fnm install 20"
    assert nv.install_command("volta", "20.11.1") == "volta install node@20.11.1"
    assert nv.install_command("mise", "22") == "mise install node@22"
    assert nv.install_command("asdf", "22") == "asdf install nodejs 22"
    assert nv.install_command("nvm", "22") == "nvm install 22"


def test_only_a_node_program_is_run_under_a_version():
    for command in ("pnpm run dev", "npm run dev -- --port 1", "PORT=1 yarn dev", "cd apps/web && pnpm dev", "node server.js",
                    "make dev"):
        assert nv.uses_node(command), command
    for command in ("python3 -m uvicorn app:app", "bin/rails server", "go run .", "docker compose up", ""):
        assert not nv.uses_node(command), command


def test_each_manager_has_one_fixed_shape_and_the_command_is_one_quoted_word():
    cmd = "pnpm --filter @co/web run dev --port 4000"
    assert nv.run_under("fnm", "20", cmd) == f"fnm exec --using=20 sh -c '{cmd}'"
    assert nv.run_under("volta", "20.11.1", cmd) == f"volta run --node 20.11.1 sh -c '{cmd}'"
    assert nv.run_under("mise", "20", cmd) == f"mise exec node@20 -- sh -c '{cmd}'"
    assert nv.run_under("asdf", "20", cmd) == f"ASDF_NODEJS_VERSION=20 sh -c '{cmd}'"
    nvm = nv.run_under("nvm", "20", cmd, "/home/me/.nvm/nvm.sh")
    assert nvm.startswith("bash -c ") and "nvm exec 20 sh -c" in nvm and "/home/me/.nvm/nvm.sh" in nvm


def test_a_command_with_a_quote_in_it_stays_one_argument():
    import shlex
    cmd = "PORT=1 pnpm run dev && echo 'done'"
    argv = shlex.split(nv.run_under("fnm", "20", cmd))
    assert argv[:4] == ["fnm", "exec", "--using=20", "sh"] and argv[-1] == cmd


def test_a_version_that_is_not_plain_numbers_changes_nothing():
    assert nv.run_under("fnm", "20; rm -rf /", "pnpm dev") == "pnpm dev"
    assert nv.run_under("nvm", "20", "pnpm dev") == "pnpm dev"  # no nvm script to source
    assert nv.run_under("unknown", "20", "pnpm dev") == "pnpm dev"


# --- the prerequisite row -------------------------------------------------------------------------------------------

class Probe:
    def __init__(self, have="v18.19.0", plan=None):
        self.have, self.plan = have, plan

    def node_version(self):
        return self.have

    def node_plan(self, spec, source=""):
        self.asked = (spec, source)
        return self.plan


NODE = [{"kind": "node", "spec": "20", "source": ".nvmrc", "why": "the repo asks for Node 20"}]


def test_a_manager_that_has_the_version_makes_the_node_prerequisite_met_and_says_how_it_is_run():
    row = app_prereqs.evaluate(NODE, Probe(plan={"manager": "fnm", "version": "20", "installed": True, "install": "fnm install 20"}))[0]
    assert row["state"] == app_prereqs.MET and "fnm" in row["label"] and "18.19.0" in row["label"]
    assert not app_prereqs.unmet([row])


def test_a_manager_that_lacks_the_version_gives_the_exact_install_command_and_never_runs_it():
    probe = Probe(plan={"manager": "volta", "version": "20", "installed": False, "install": "volta install node@20"})
    row = app_prereqs.evaluate(NODE, probe)[0]
    assert row["state"] == app_prereqs.MISSING and "volta install node@20" in row["fix"] and "never installs" in row["fix"]
    assert probe.asked == ("20", ".nvmrc")


def test_with_no_manager_the_old_advice_stands():
    row = app_prereqs.evaluate(NODE, Probe(plan=None))[0]
    assert row["state"] == app_prereqs.MISSING and "nvm use" in row["fix"]


def test_a_matching_node_needs_no_manager():
    row = app_prereqs.evaluate(NODE, Probe(have="v20.2.0", plan=None))[0]
    assert row["state"] == app_prereqs.MET and row["label"].startswith("Node 20.2.0 matches")
