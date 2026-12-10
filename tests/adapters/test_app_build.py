"""Builds an app needs before it starts: run when their folder is missing, never otherwise, and a failure says it is the build."""
import subprocess

import pytest

from pokepod.adapters.env import app_build, app_probe
from pokepod.domain.execution.app_failure import AppStartFailure

STEP = {"kind": "build", "command": "pnpm --filter @co/ui run build", "outputs": ["packages/ui/dist"], "auto": True,
        "why": "@co/ui is imported from dist"}


def recorder(code=0, out="", err=""):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, code, out, err)
    run.calls = calls
    return run


def test_a_build_whose_folder_is_missing_runs_in_the_checkout_with_stdin_closed(tmp_path):
    run = recorder()
    assert app_build.ensure(tmp_path, [STEP], run=run) == [STEP["command"]]
    argv, kw = run.calls[0]
    assert argv == ["pnpm", "--filter", "@co/ui", "run", "build"] and kw["cwd"] == str(tmp_path)
    assert kw["stdin"] == subprocess.DEVNULL and kw["env"]["CI"] == "1"


def test_a_build_whose_folder_is_there_does_not_run(tmp_path):
    (tmp_path / "packages/ui/dist").mkdir(parents=True)
    (tmp_path / "packages/ui/dist/index.js").write_text("x")
    run = recorder()
    assert app_build.ensure(tmp_path, [STEP], run=run) == [] and run.calls == []


def test_any_folder_of_a_docs_build_is_enough(tmp_path):
    step = {"kind": "build", "command": "npm run build", "outputs": ["dist", "build", ".next"], "any": True, "auto": True}
    (tmp_path / ".next").mkdir()
    (tmp_path / ".next/x").write_text("x")
    run = recorder()
    assert app_build.ensure(tmp_path, [step], run=run) == [] and not run.calls


def test_only_builds_pokepod_can_place_run_and_seeds_and_migrations_never_do(tmp_path):
    steps = [{"kind": "build", "command": "pnpm run build", "outputs": [], "auto": False},
             {"kind": "seed", "command": "pnpm run db:seed"}, {"kind": "migrate", "command": "pnpm run db:migrate"},
             {"kind": "build", "command": "x", "outputs": ["dist"], "auto": False}]
    run = recorder()
    assert app_build.ensure(tmp_path, steps, run=run) == [] and run.calls == []


def test_a_failed_build_is_a_start_failure_of_its_own_with_the_tail_and_the_fix(tmp_path):
    run = recorder(code=2, out="compiling\n", err="error TS2307: Cannot find module 'zod'\n")
    with pytest.raises(AppStartFailure) as e:
        app_build.ensure(tmp_path, [STEP], run=run)
    assert e.value.state == "build" and e.value.exit_code == 2 and "Cannot find module 'zod'" in e.value.tail
    assert "pnpm --filter @co/ui run build" in e.value.ask and e.value.finding["kind"] == "build_failed"
    assert e.value.finding["line"].startswith("error TS2307")


def test_a_build_that_does_not_finish_or_cannot_run_is_said_so(tmp_path):
    def slow(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)

    with pytest.raises(AppStartFailure) as e:
        app_build.ensure(tmp_path, [STEP], run=slow, timeout=60)
    assert "did not finish" in str(e.value) and e.value.state == "build"

    def missing(argv, **kw):
        raise FileNotFoundError("pnpm")

    with pytest.raises(AppStartFailure) as e:
        app_build.ensure(tmp_path, [STEP], run=missing)
    assert "could not run" in str(e.value)


def test_each_step_runs_in_order_and_the_first_failure_stops_the_rest(tmp_path):
    first = {**STEP, "command": "pnpm --filter @co/tokens run build", "outputs": ["packages/tokens/build"]}
    seen = []

    def run(argv, **kw):
        seen.append(argv[2])
        return subprocess.CompletedProcess(argv, 1 if argv[2] == "@co/tokens" else 0, "", "boom")

    with pytest.raises(AppStartFailure):
        app_build.ensure(tmp_path, [first, STEP], run=run)
    assert seen == ["@co/tokens"]


def test_try_it_builds_first_and_a_failed_build_is_the_answer_not_a_start(tmp_path):
    called = []

    def prepare(repo):
        called.append(repo)
        raise AppStartFailure("building before the app starts failed: `x`", command="x", state="build", exit_code=1, tail="t",
                              ask="fix it")

    out = app_probe.prove("true {port}", repo=str(tmp_path), prepare=prepare)
    assert out["ok"] is False and out["state"] == "build" and "building before the app starts failed" in out["message"]
    assert called == [str(tmp_path)]
