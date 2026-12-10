"""A Node app's prerequisites include the Node version it asks for and that its packages are installed, and more of a
repo's dev-server script names are found."""
import json

from pokepod.domain.workspace import app_candidates, app_prereqs

PNPM = ["package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "apps"]


def files(**by_path):
    return lambda path: by_path.get(path.replace("__", "/"), "")


def found(scripts, extra=None, root_scripts=None):
    texts = {"package.json": json.dumps({"name": "root", "scripts": root_scripts or {}}),
             "pnpm-workspace.yaml": "packages:\n  - 'apps/*'\n",
             "apps/link/package.json": json.dumps({"name": "@co/link", "scripts": scripts}), **(extra or {})}
    return app_candidates.candidates(PNPM, lambda p: texts.get(p, ""), lambda d: ["link"] if d == "apps" else [])


class Probe:
    def __init__(self, node="v20.11.1", deps=True):
        self._node, self._deps = node, deps

    def node_version(self):
        return self._node

    def deps_installed(self):
        return self._deps


def test_a_node_app_lists_the_version_it_asks_for_and_that_its_packages_are_installed():
    [c] = [c for c in found({"dev": "astro dev"}, {"apps/link/.nvmrc": "22\n"}) if c["source"] == "apps/link/package.json"]
    kinds = {p["kind"]: p for p in c["prereqs"]}
    assert kinds["node"]["spec"] == "22" and kinds["node"]["source"] == "apps/link/.nvmrc"
    assert "deps" in kinds


def test_no_node_version_file_means_no_node_row_but_packages_are_still_checked():
    [c] = [c for c in found({"dev": "astro dev"}) if c["source"] == "apps/link/package.json"]
    assert [p["kind"] for p in c["prereqs"]] == ["deps"]


def test_the_wrong_node_is_a_missing_prerequisite_with_the_exact_fix():
    rows = app_prereqs.evaluate([{"kind": "node", "spec": "22", "source": ".nvmrc"}], Probe(node="v18.19.0"))
    [row] = rows
    assert row["state"] == app_prereqs.MISSING and row["fixer"] == "person"
    assert "22" in row["label"] and "18.19.0" in row["label"] and "nvm use" in row["fix"] and ".nvmrc" in row["fix"]


def test_the_right_node_is_met_and_no_node_at_all_is_missing():
    spec = {"kind": "node", "spec": ">=20", "source": "package.json (engines.node)"}
    assert app_prereqs.evaluate([spec], Probe(node="v20.1.0"))[0]["state"] == app_prereqs.MET
    assert app_prereqs.evaluate([spec], Probe(node=""))[0]["state"] == app_prereqs.MISSING


def test_a_spec_that_cannot_be_read_is_not_reported_as_wrong():
    assert app_prereqs.evaluate([{"kind": "node", "spec": "lts/*", "source": ".nvmrc"}], Probe(node="v18.0.0")) == []


def test_missing_packages_say_how_to_install_them():
    [row] = app_prereqs.evaluate([{"kind": "deps"}], Probe(deps=False))
    assert row["state"] == app_prereqs.MISSING and "install" in row["fix"]
    assert app_prereqs.evaluate([{"kind": "deps"}], Probe(deps=True))[0]["state"] == app_prereqs.MET


def test_a_probe_that_cannot_answer_adds_no_rows():
    class Silent:
        pass

    assert app_prereqs.evaluate([{"kind": "node", "spec": "22", "source": ".nvmrc"}, {"kind": "deps"}], Silent()) == []


def test_other_dev_server_script_names_are_found_after_the_usual_ones():
    scripts = {"build": "astro build", "develop": "gatsby develop", "start:dev": "nest start --watch", "dev:local": "vite",
               "start:prod": "node dist/main", "test": "vitest", "dev:build": "vite build", "start": "node server.js"}
    commands = [c["command"] for c in found(scripts) if c["source"] == "apps/link/package.json"]
    assert commands[:1] == ["pnpm --filter @co/link run start"] or "pnpm --filter @co/link run start" in commands
    for wanted in ("develop", "start:dev", "dev:local"):
        assert any(c.startswith(f"pnpm --filter @co/link run {wanted}") for c in commands), wanted
    for refused in ("start:prod", "dev:build", "build", "test"):
        assert not any(c.startswith(f"pnpm --filter @co/link run {refused}") for c in commands), refused
