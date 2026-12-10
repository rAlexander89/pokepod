"""A start log that says the machine or the checkout is the problem is never read as a wrong script."""
import pytest

from pokepod.domain.shared import start_error as se


@pytest.mark.parametrize("log, kind, name", [
    ("sh: astro: command not found", se.MISSING_TOOL, "astro"),
    ("> pnpm exec astro dev\n/bin/sh: sst: command not found", se.MISSING_TOOL, "sst"),
    ("Error: spawn pnpm ENOENT", se.MISSING_TOOL, "pnpm"),
    ("Error: Cannot find module 'vite'\nRequire stack:\n- /x/a.js", se.MISSING_DEPS, "vite"),
    ("Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'astro' imported from /x/astro.config.mjs", se.MISSING_DEPS, "astro"),
    ("Failed to resolve import \"@co/ui\" from \"src/a.tsx\". Does the file exist?", se.MISSING_DEPS, "@co/ui"),
    ("Error: Vite requires Node.js version 20.19+ or 22.12+. You are using Node.js 18.19.0.", se.WRONG_NODE, ""),
    (" ERR_PNPM_UNSUPPORTED_ENGINE  Unsupported environment (bad pnpm and/or Node.js version)", se.WRONG_NODE, ""),
    ("ERR_PNPM_NO_SCRIPT  Missing script: dev", se.WRONG_SCRIPT, ""),
    ("make: *** No rule to make target 'dev'.  Stop.", se.WRONG_SCRIPT, ""),
])
def test_the_line_is_told_apart(log, kind, name):
    found = se.find(log)
    assert found.kind == kind and found.name == name
    assert se.fatal(log) is not None  # it will not clear up by waiting


def test_a_missing_relative_module_is_the_apps_own_error_not_an_install_problem():
    assert se.find("Error: Cannot find module './local'").kind == se.OTHER


def test_an_engine_warning_never_stops_an_app():
    assert se.find("npm warn EBADENGINE Unsupported engine { package: 'x' }") is None


def test_a_missing_build_output_says_to_build_first():
    found = se.find("Error: Cannot find module '/repo/dist/index.js'")
    assert found.kind == se.MISSING_FILE and "build step" in se.fix_for(found)
    assert "build step" not in se.fix_for(se.Finding(se.MISSING_FILE, "x", ".env.local"))


def test_each_new_kind_has_a_fix_and_a_label():
    for kind in (se.MISSING_TOOL, se.MISSING_DEPS, se.WRONG_NODE):
        assert se.fix_for(se.Finding(kind, "line", "thing")) and se.LABELS[kind]
    assert "`astro`" in se.fix_for(se.Finding(se.MISSING_TOOL, "l", "astro")) and "install" in se.fix_for(se.Finding(se.MISSING_TOOL, "l", "astro"))
