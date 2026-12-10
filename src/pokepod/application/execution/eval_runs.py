"""Running the agents on a person's own eval cases.

A run starts a throwaway checkout at the case's commit, gives dev the case text, lets it work, then checks the result with
the case's test command (after copying in any hidden test files). The agent is told it is an experiment and not to commit.
Only dev is replayed for now: planners and QA are not part of a run, so plan-step counts stay at zero.

Nothing here touches the board, a ticket's branch or the main checkout. It spends the person's model tokens, so `plan`
says what a run is expected to cost, from earlier runs, before any run starts, and the caller asks first.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Callable

from pokepod.domain.execution import agent_run, evals
from pokepod.domain.execution.agent_run import AgentRunRequest

BRIEF = (
    "This is an evaluation run, not a real ticket. Make the change the task below asks for, in this checkout. Do not "
    "commit, push, or move anything. Stop when you believe it is done; your work is then checked by tests you cannot see. "
    "End your last message with one line, `Outcome: ` and one of followed, better_way, found_bug or disagreed (you "
    "followed the task as written, found a better way, found a hidden bug or surprise, or disagree with the task) and a "
    "reason.\n\n"
    "# Task: {title}\n\n{brief}\n")


class EvalLab:
    def __init__(self, *, store, runner, trees, role_prompt: Callable[[str], str], runs_dir: Path, db_path: str,
                 clock: Callable[[], float], test_runner: Callable[[list[str], Path], bool], access: bool = False):
        self._store, self._runner, self._trees = store, runner, trees
        self._role_prompt, self._runs_dir, self._db_path = role_prompt, Path(runs_dir), db_path
        self._clock, self._access = clock, access
        self._test_runner = test_runner

    def add_case(self, source: str, **fields) -> int:
        return self._store.add_case(evals.case(**fields), source, int(self._clock()))

    def plan(self, case_ids: list[int], repeats: int, variant: str) -> dict:
        """Runs to make and the tokens one run has cost before under this variant (None when it has not run)."""
        before = [r for r in self._store.results(variant)]
        mean = round(sum(evals.spent(r["tokens"]) for r in before) / len(before)) if before else None
        runs = len(case_ids) * repeats
        return {"runs": runs, "per_run": mean, "total": None if mean is None else mean * runs}

    def run(self, case_id: int, *, variant: str, model: str = "", dev_prompt: str | None = None,
            timeout: float = 1800.0) -> dict:
        case = self._store.case(case_id)
        if case is None:
            raise evals.EvalError(f"no case {case_id}")
        started = self._clock()
        system = agent_run.compose_system_prompt(dev_prompt if dev_prompt is not None else self._role_prompt("dev"), "", "")
        run_dir = self._runs_dir / "evals" / f"{variant}-{case_id}-{int(started)}"
        with self._trees.at(case["start"]) as tree:
            outcome = self._runner.run(AgentRunRequest(
                worktree=tree, prompt=BRIEF.format(title=case["title"], brief=case["brief"]), system_prompt=system,
                model=model, run_dir=run_dir, role="dev", access=self._access, timeout=timeout, tools=("git_log",),
                gateway_env=agent_run.gateway_env(
                    role="dev", key=f"EVAL-{case_id}", db_path=self._db_path, worktree=tree, test_cmd="", app_cmd="",
                    app_url="", bot_email="", credentials_path="", regression_url="", on_dev=False, tools=("git_log",),
                    run_dir=str(run_dir))))
            passed = None if outcome.timed_out else self._check(case, tree)
        usage = outcome.usage
        tokens = {"new_input": getattr(usage, "new_input", 0), "output": getattr(usage, "output", 0),
                  "cache_write": getattr(usage, "cache_write", 0), "cache_read": getattr(usage, "cache_read", 0)}
        record = evals.result(case_id=case_id, variant=variant, model=model or getattr(usage, "model", "") or "",
                              changed_roles=["dev"] if dev_prompt is not None else [], passed=passed, tokens=tokens,
                              seconds=self._clock() - started, report=evals.parse_report(outcome.final))
        self._store.add_result(record, str(run_dir), int(self._clock()))
        return record

    def _check(self, case: dict, tree: Path) -> bool | None:
        if case["check"] != "tests":
            return None  # a judge has not been asked
        hidden = case["hidden"]
        for name in hidden.get("files", []):
            content = self._trees.show(hidden["commit"], name)
            if content is not None:
                (tree / name).parent.mkdir(parents=True, exist_ok=True)
                (tree / name).write_text(content)
        return self._test_runner(shlex.split(case["test_cmd"]), tree)

