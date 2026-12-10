"""The checklist rows for tools, builds, seeds, migrations and the Python and Ruby packages."""
from pokepod.domain.workspace import app_prereqs as ap


class Probe:
    def __init__(self, tools=(), outputs=False, imports=True, bundle=True):
        self.tools, self.outputs, self.imports, self.bundle = set(tools), outputs, imports, bundle

    def tool_present(self, name):
        return name in self.tools

    def outputs_exist(self, paths, any_of=False):
        self.asked = (list(paths), any_of)
        return self.outputs

    def python_imports(self, interpreter, module, folder=""):
        self.imported = (interpreter, module, folder)
        return self.imports

    def bundle_ready(self, folder=""):
        return self.bundle


def rows(prereqs, probe):
    return ap.evaluate(prereqs, probe)


def test_a_missing_program_is_missing_with_how_to_get_it_and_a_present_one_is_met():
    found = rows([{"kind": "tool", "name": "go"}, {"kind": "tool", "name": "foreman"}], Probe(tools={"go"}))
    assert [(r["state"], r["label"]) for r in found] == [("met", "`go` is installed"), ("missing", "`foreman` is installed")]
    assert "gem install foreman" in found[1]["fix"]
    assert ap.unmet(found) == [found[1]]


def test_a_tool_name_that_is_not_a_plain_word_is_never_looked_up():
    assert rows([{"kind": "tool", "name": "go; rm -rf /"}], Probe()) == []


def test_a_build_that_is_not_there_yet_is_a_note_pokepod_acts_on_and_not_a_stop():
    step = {"kind": "build", "command": "pnpm --filter @co/ui run build", "outputs": ["packages/ui/dist"], "auto": True,
            "why": "@co/ui is imported from dist"}
    probe = Probe(outputs=False)
    row = rows([step], probe)[0]
    assert row["state"] == ap.NOTE and row["badge"] == "Pokepod builds it" and "before the app starts" in row["label"]
    assert ap.unmet([row]) == [] and ap.ask([row]) == ""
    assert probe.asked == (["packages/ui/dist"], False)
    assert rows([step], Probe(outputs=True))[0]["state"] == ap.MET


def test_a_build_pokepod_cannot_place_is_said_with_its_command_and_never_run():
    row = rows([{"kind": "build", "command": "pnpm run build", "outputs": [], "auto": False, "why": "Build first."}], Probe())[0]
    assert row["state"] == ap.NOTE and "pnpm run build" in row["fix"] and row["badge"] == "to do"


def test_a_seed_or_a_migration_is_a_note_with_its_command_and_does_not_stop_a_start():
    found = rows([{"kind": "migrate", "command": "bin/rails db:migrate", "why": "x"},
                  {"kind": "seed", "command": "", "why": "Seed the database before you start the app."}], Probe())
    assert [r["state"] for r in found] == [ap.NOTE, ap.NOTE]
    assert "bin/rails db:migrate" in found[0]["label"] and "does not run it for you" in found[0]["fix"]
    assert "Seed the database" in found[1]["label"] and found[1]["badge"] == "check"
    assert ap.unmet(found) == []


def test_python_packages_are_checked_for_the_interpreter_the_app_runs_with():
    probe = Probe(imports=False)
    row = rows([{"kind": "deps", "stack": "python", "module": "uvicorn", "interpreter": ".venv/bin/python", "folder": "apps/api"}],
               probe)[0]
    assert row["state"] == ap.MISSING and "pip install" in row["fix"] and probe.imported == (".venv/bin/python", "uvicorn", "apps/api")
    assert rows([{"kind": "deps", "stack": "python", "module": "flask", "interpreter": ""}], Probe())[0]["state"] == ap.MET


def test_a_project_run_through_uv_or_poetry_installs_for_itself_so_nothing_is_asked():
    assert rows([{"kind": "deps", "stack": "python", "module": "flask", "interpreter": "", "runner": "uv run"}], Probe()) == []


def test_gems_are_checked_with_bundler():
    assert rows([{"kind": "deps", "stack": "ruby", "folder": ""}], Probe(bundle=False))[0]["fix"].startswith("Run `bundle install`")
    assert rows([{"kind": "deps", "stack": "ruby", "folder": ""}], Probe(bundle=True))[0]["state"] == ap.MET
