"""Paired runs: one task, two paths, measured the same way.

Both arms start from the same commit, each in a throwaway checkout of its own.

  harness  Pokepod's set-up: the staff agent plans, then dev works with Pokepod's prompt, its tool grants and its notes
           about the app. One agent at a time, in that order.
  naked    Claude Code, given the task text and nothing else of Pokepod's: no prompts, no plan, no notes, no fix memory, no
           tools of ours. It can read and edit files, read git and run the one test command, as the harness arm's dev can.

Then, for each arm and by the same code, the checkout is measured: the diff, the project's test command, the render check, and
a judge that reads the result without being told which arm it came from. Neither arm pushes, opens a pull request or comments
on a tracker. Nothing here touches the board, a ticket's branch or the main checkout, until a person adopts one arm.

At most two agents are live in a paired run, one from each arm (see `PairedGate`). Each live agent holds one place under the
normal limit on agent runs, so other tickets cannot go over that limit while a paired run is going.
"""

from __future__ import annotations

import contextlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Iterator

from pokepod.domain.execution import agent_run, paired, run_output
from pokepod.domain.execution.agent_run import AgentRunRequest

HARNESS_ROLES = ("staff", "dev")  # in this order, one at a time
LAB_TOOLS = ("git_log", "git_show", "git_blame", "run_tests")  # the gateway tools a lab run may be given: no ticket, no comments
SLOT_ROLE = "paired"  # how the naked arm is known to the normal limit on agent runs: it has no role on the board
JUDGE_WAIT = 600.0

PLAN_BRIEF = (
    "This is an evaluation of the harness on a task, not a real ticket. Read the code this task touches and write the plan "
    "dev should follow: the steps, the files each one touches, and what to check at the end. Change nothing.\n\n"
    "# Task: {title}\n\n{brief}\n")
DEV_BRIEF = (
    "This is an evaluation of the harness on a task, not a real ticket. Make the change the task asks for, in this checkout. "
    "Do not commit, push or move anything. Follow the plan below unless you find it wrong; if you depart from it, say why. "
    "End your last message with one line, `Outcome: ` and one of followed, better_way, found_bug or disagreed, and a reason.\n\n"
    "# Task: {title}\n\n{brief}\n\n# Plan from staff\n\n{plan}\n{notes}")
NAKED_BRIEF = "{title}\n\n{brief}\n"  # the task as a person would paste it, and nothing else
JUDGE_SYSTEM = (
    "You judge a finished piece of work against its task. You are not told who or what did it, and you must not guess. "
    "Read the task, the checks that were run, and the change, then look at the files in this checkout. Say whether the "
    "task is done. End your last message with one line: `Verdict: pass`, `Verdict: partial` or `Verdict: fail`, then a short reason.")
JUDGE_BRIEF = "# Task\n\n{title}\n\n{brief}\n\n# Checks that were run\n\n{checks}\n\n# The change (diff against the starting point)\n\n{patch}\n"


class PairedGate:
    """The cap on live agents in one paired run, in code: one per arm, two in all. An agent may go live only inside `agent()`.

    A paired agent also takes a place under the normal limit on agent runs (`slot`), waiting for one when there is none, so a
    paired run shares the global limit with every other ticket and never goes over it. The cap here is checked first and
    raises: an arm's roles run one after another, so reaching it means a bug, not a wait."""

    def __init__(self, pair_id: int, *, slot: Callable[[str, str], tuple], sleep: Callable[[float], None],
                 clock: Callable[[], float], wait_limit: float = 600.0, poll: float = 2.0):
        self._id, self._slot, self._sleep, self._clock = pair_id, slot, sleep, clock
        self._wait_limit, self._poll = wait_limit, poll
        self._lock = threading.Lock()
        self.live = {a: 0 for a in paired.ARMS}
        self.peak = {"harness": 0, "naked": 0, "total": 0}
        self.waited = {a: 0.0 for a in paired.ARMS}
        self.agents = {a: 0 for a in paired.ARMS}

    @contextlib.contextmanager
    def agent(self, arm: str, role: str) -> Iterator[None]:
        key = f"paired-{self._id}-{arm}"
        with self._lock:  # the cap first: a second agent of one arm, or a third in all, is refused outright
            why = paired.admit(self.live, arm)
            if why:
                raise paired.LimitReached(why)
            self.live[arm] += 1  # reserved while it waits for a place under the global limit, so no other agent slips in
        release = None
        try:
            started = self._clock()
            while True:
                release, why = self._slot(role if arm == "harness" else SLOT_ROLE, key)
                if release is not None:
                    break
                if self._clock() - started >= self._wait_limit:
                    raise paired.PairedError(f"no place under the limit on agent runs after waiting: {why}")
                self._sleep(self._poll)
            with self._lock:
                self.waited[arm] += self._clock() - started
                self.agents[arm] += 1
                self.peak[arm] = max(self.peak[arm], self.live[arm])
                self.peak["total"] = max(self.peak["total"], sum(self.live.values()))
            yield
        finally:
            with self._lock:
                self.live[arm] -= 1
            if release is not None:
                release()


class GatedRunner:
    """An agent runner for one arm that goes through the gate and keeps the time each agent took (not the time it waited)."""

    def __init__(self, inner, gate: PairedGate, arm: str, clock: Callable[[], float]):
        self._inner, self._gate, self._arm, self._clock = inner, gate, arm, clock
        self.runs: list[dict] = []

    def run(self, request: AgentRunRequest):
        with self._gate.agent(self._arm, request.role):
            started = self._clock()
            result = self._inner.run(request)
            self.runs.append({"role": request.role, "seconds": self._clock() - started, "result": result})
        return result

    def work(self) -> list[dict]:
        return [r for r in self.runs if r["role"] != "judge"]


def _usage(result) -> dict:
    u = getattr(result, "usage", None)
    return {"new_input": getattr(u, "new_input", 0) or 0, "output": getattr(u, "output", 0) or 0,
            "cache_write": getattr(u, "cache_write", 0) or 0, "cache_read": getattr(u, "cache_read", 0) or 0}


def _final(result) -> str:
    return str((getattr(result, "final", None) or {}).get("result") or "")


def _stream(result) -> dict:
    path = getattr(result, "output_path", None)
    try:
        return paired.stream_stats(Path(path).read_text(errors="replace")) if path and Path(path).is_file() else {}
    except OSError:
        return {}


class PairedLab:
    def __init__(self, *, store, runner, trees, role_prompt: Callable[[str], str], tool_grants: Callable[[str], tuple | None],
                 test_runner: Callable[[list[str], Path], bool], runs_dir: Path, db_path: str, clock: Callable[[], float],
                 draw: Callable[[], float], slot: Callable[[str, str], tuple], sleep: Callable[[float], None],
                 render_check: Callable[[Path], dict | None] | None = None, context: Callable[[str], str] | None = None,
                 enabled: Callable[[], bool] = lambda: True, per_week: Callable[[], int] = lambda: paired.DEFAULT_PER_WEEK,
                 access: bool = False, wait_limit: float = 600.0):
        self._store, self._runner, self._trees = store, runner, trees
        self._role_prompt, self._tool_grants, self._test_runner = role_prompt, tool_grants, test_runner
        self._runs_dir, self._db_path, self._clock, self._draw = Path(runs_dir), db_path, clock, draw
        self._slot, self._sleep, self._render, self._context = slot, sleep, render_check, context
        self._enabled, self._per_week, self._access, self._wait_limit = enabled, per_week, access, wait_limit

    # --- making a pair ---------------------------------------------------------------------------------------------------

    def create(self, *, source: str, ref: str, title: str, brief: str, start: str, nature: str = "other", app: str = "",
               test_cmd: str = "", timeout: float = paired.DEFAULT_TIMEOUT, token_cap: int = 0) -> int:
        """Record a paired run (nothing runs yet). Refused when paired runs are off or this week's cap is used."""
        title, brief, start = title.strip(), brief.strip(), start.strip()
        if not title or not brief:
            raise paired.PairedError("a paired run needs a title and the task text")
        if not start:
            raise paired.PairedError("a paired run needs the commit to start from")
        now = int(self._clock())
        why = paired.may_start(self._enabled(), self._per_week(), self._store.started_since(paired.week_start(now)))
        if why:
            raise paired.PairedError(why)
        try:
            commit = self._trees.resolve(start)
        except ValueError as e:
            raise paired.PairedError(str(e)) from e
        return self._store.create(
            source=source, ref=str(ref), title=title[:200], brief=brief[:20000], start=commit, nature=nature,
            app=app, test_cmd=test_cmd[:500], order=paired.order(self._draw()), labels=paired.labels(self._draw()),
            budget={"timeout": float(timeout), "token_cap": int(token_cap)}, now=now)

    # --- running it ------------------------------------------------------------------------------------------------------

    def run(self, pair_id: int, *, model: str = "", parallel: bool = False) -> dict:
        pair = self._store.get(pair_id)
        if pair is None:
            raise paired.PairedError(f"no paired run {pair_id}")
        if pair["status"] not in ("queued", "failed"):
            raise paired.PairedError(f"paired run {pair_id} is {pair['status']}")
        self._store.set_status(pair_id, "running")
        self._store.set_model(pair_id, model)
        gate = PairedGate(pair_id, slot=self._slot, sleep=self._sleep, clock=self._clock, wait_limit=self._wait_limit)
        order = pair["order"] or list(paired.ARMS)
        for arm in order:
            self._store.set_arm(pair_id, arm, status="running", started_at=int(self._clock()))
        if parallel:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = {arm: pool.submit(self._arm, pair, arm, gate, model) for arm in order}
                outcomes = {arm: f.result() for arm, f in futures.items()}
        else:
            outcomes = {arm: self._arm(pair, arm, gate, model) for arm in order}
        for arm, out in outcomes.items():  # written here, on the caller's thread and connection
            self._store.set_arm(pair_id, arm, status=out["status"], metrics=out["metrics"], summary=out["summary"],
                                patch_path=out["patch_path"], run_dir=out["run_dir"], error=out["error"], waited=gate.waited[arm])
        failed = [a for a, o in outcomes.items() if o["status"] == "failed"]
        status = "failed" if len(failed) == len(outcomes) else "done"
        self._store.set_status(pair_id, status, note=f"{', '.join(failed)} arm failed" if failed and status == "done" else "",
                               now=int(self._clock()), peak_live=gate.peak)
        return self._store.get(pair_id)

    def _arm(self, pair: dict, arm: str, gate: PairedGate, model: str) -> dict:
        run_dir = self._runs_dir / "paired" / f"{pair['id']}-{arm}"
        runner = GatedRunner(self._runner, gate, arm, self._clock)
        try:
            return self._work(pair, arm, runner, run_dir, model)
        except Exception as e:  # one arm failing does not stop the other; the reason is kept, with secrets out of it
            return {"status": "failed", "metrics": {}, "summary": "", "patch_path": "", "run_dir": str(run_dir),
                    "error": run_output.redact(str(e))[:600]}

    def _work(self, pair: dict, arm: str, runner: GatedRunner, run_dir: Path, model: str) -> dict:
        budget, test_cmd = pair["budget"], pair["test_cmd"]
        timeout = float(budget.get("timeout") or paired.DEFAULT_TIMEOUT)
        cap = int(budget.get("token_cap") or 0)
        run_dir.mkdir(parents=True, exist_ok=True)
        with self._trees.at(pair["start"]) as tree:
            capped = False
            if arm == "harness":
                capped = self._harness(pair, runner, tree, run_dir, model, timeout, cap, test_cmd)
            else:
                runner.run(AgentRunRequest(
                    worktree=tree, prompt=NAKED_BRIEF.format(title=pair["title"], brief=pair["brief"]), system_prompt="",
                    model=model, run_dir=run_dir / "naked", role="naked", access=self._access, timeout=timeout, tools=(),
                    gateway_env={"POKEPOD_ALLOW_BASH": json.dumps([test_cmd] if test_cmd else [])}))
            work = runner.work()
            tokens = {k: sum(_usage(r["result"])[k] for r in work) for k in ("new_input", "output", "cache_write", "cache_read")}
            capped = capped or bool(cap and sum(tokens.get(k, 0) for k in ("new_input", "output", "cache_write")) > cap)
            snap = self._trees.snapshot(tree, pair["start"])
            files = paired.numstat(snap["numstat"])
            passed = self._tests(test_cmd, tree)
            render = self._render(tree) if self._render else None
            verdict = self._judge(pair, arm, runner, tree, run_dir, model, timeout, passed, render, snap["patch"])
            last = work[-1]["result"] if work else None
            facts = {"tokens": tokens, "seconds": sum(r["seconds"] for r in work), "files": files, "patch": snap["patch"],
                     "folders": paired.area(pair["brief"] + "\n" + pair["title"]), "tests_passed": passed, "render": render,
                     "judge": verdict, "timed_out": any(getattr(r["result"], "timed_out", False) for r in work),
                     "exit_code": getattr(last, "exit_code", None), "final": _final(last) if last else "", "roles": len(work),
                     "stream": _sum_streams([_stream(r["result"]) for r in work])}
        metrics = paired.measure(facts)
        metrics["capped"] = capped
        metrics["waited_seconds"] = round(runner._gate.waited[arm], 1)
        metrics["roles"] = [r["role"] for r in work]
        patch_path = run_dir / "change.patch"
        patch_path.write_text(snap["patch"][:paired.MAX_PATCH])
        patch_path.chmod(0o600)
        summary = run_output.redact(_final(last) if last else "")[:paired.MAX_SUMMARY]
        return {"status": "done", "metrics": metrics, "summary": summary, "patch_path": str(patch_path), "run_dir": str(run_dir),
                "error": ""}

    def _harness(self, pair: dict, runner: GatedRunner, tree: Path, run_dir: Path, model: str, timeout: float, cap: int,
                 test_cmd: str) -> bool:
        """Staff plans, then dev works from the plan. They take turns: never two agents of this arm at once. True when the
        token cap stopped it before dev."""
        env = lambda role, tools: agent_run.gateway_env(  # noqa: E731
            role=role, key=f"PAIRED-{pair['id']}", db_path=self._db_path, worktree=tree, test_cmd=test_cmd, app_cmd="", app_url="",
            bot_email="", credentials_path="", regression_url="", on_dev=False, tools=tools, run_dir=str(run_dir / role))
        read = self._grant("staff", ("git_log", "git_show", "git_blame"))
        plan_run = runner.run(AgentRunRequest(
            worktree=tree, prompt=PLAN_BRIEF.format(title=pair["title"], brief=pair["brief"]),
            system_prompt=agent_run.compose_system_prompt(self._role_prompt("staff"), "", ""), model=model,
            run_dir=run_dir / "staff", role="staff", access=self._access, timeout=timeout, tools=read, gateway_env=env("staff", read)))
        used = sum(_usage(plan_run)[k] for k in ("new_input", "output", "cache_write"))
        if cap and used > cap:
            return True
        notes = ""
        if self._context:
            try:
                notes = self._context(pair["app"])
            except Exception:
                notes = ""
        tools = self._grant("dev", LAB_TOOLS if test_cmd else tuple(t for t in LAB_TOOLS if t != "run_tests"))
        runner.run(AgentRunRequest(
            worktree=tree, system_prompt=agent_run.compose_system_prompt(self._role_prompt("dev"), "", ""), model=model,
            prompt=DEV_BRIEF.format(title=pair["title"], brief=pair["brief"], plan=_final(plan_run) or "(no plan was written)",
                                    notes=("\n# What Pokepod knows about this app\n\n" + notes + "\n") if notes else ""),
            run_dir=run_dir / "dev", role="dev", access=self._access, timeout=timeout, tools=tools, gateway_env=env("dev", tools)))
        return False

    def _grant(self, role: str, wanted: tuple[str, ...]) -> tuple[str, ...]:
        """The lab tools this role is granted: what the person configured for the role, within what a lab run may have."""
        try:
            grants = self._tool_grants(role)
        except Exception:
            grants = None
        given = tuple(t for t in wanted if grants is None or t in grants)
        return given or ("git_log",)  # never empty: no grants would mean the role's whole profile, commit and comments included

    def _tests(self, test_cmd: str, tree: Path) -> bool | None:
        if not test_cmd:
            return None
        import shlex
        return bool(self._test_runner(shlex.split(test_cmd), tree))

    def _judge(self, pair: dict, arm: str, runner: GatedRunner, tree: Path, run_dir: Path, model: str, timeout: float,
               passed: bool | None, render: dict | None, patch: str) -> dict | None:
        """The same check for both arms: a read-only agent reads the task, the checks and the diff, and says if it is done.
        It is told nothing of the arm, and it does its reading in the arm's own place under the cap."""
        checks = [f"tests: {'not run (no test command)' if passed is None else ('passed' if passed else 'failed')}"]
        if render:
            checks.append(f"app render check: {'ok' if render.get('ok') else 'not ok'} {render.get('detail', '')}".strip())
        try:
            result = runner.run(AgentRunRequest(
                worktree=tree, system_prompt=JUDGE_SYSTEM, model=model, run_dir=run_dir / "judge", role="judge", access=self._access,
                timeout=min(timeout, JUDGE_WAIT * 3), tools=(), gateway_env={},
                prompt=JUDGE_BRIEF.format(title=pair["title"], brief=pair["brief"], checks="\n".join(checks),
                                          patch=patch[:60000] or "(no change)")))
        except paired.LimitReached:
            raise
        except Exception:
            return None  # the arm's own work stands; it is simply not judged
        return paired.parse_judge(_final(result))

    # --- what a person does with it --------------------------------------------------------------------------------------

    def give_verdict(self, pair_id: int, choice: str, reason: str = "", scores: dict | None = None) -> dict:
        """The person's blind verdict, as A, B or equal, with an optional 1 to 5 score for each of A and B. It names the arm
        and so reveals which was which."""
        pair = self._store.get(pair_id)
        if pair is None or pair["status"] != "done":
            raise paired.PairedError("a verdict can be given once both arms have finished")
        if pair["verdict"]:
            raise paired.PairedError("a verdict was already given")
        arm = paired.verdict_arm(choice, pair["labels"])
        quality = paired.scores_by_arm(scores, pair["labels"])
        self._store.set_verdict(pair_id, arm, run_output.redact(reason.strip())[:paired.MAX_REASON], int(self._clock()), quality)
        return self._store.get(pair_id)

    def adopt(self, pair_id: int, arm: str, key: str, worktree_for: Callable[[str], Path], apply: Callable[[Path, str, str], None]) -> dict:
        """Continue the normal flow from one arm's result: its diff is applied to the ticket's own checkout and committed there.
        The other arm is kept, as its diff, for comparison."""
        pair = self._store.get(pair_id)
        if pair is None or arm not in paired.ARMS or arm not in pair["arms"]:
            raise paired.PairedError("choose harness or naked")
        if pair["adopted_arm"]:
            raise paired.PairedError(f"the {pair['adopted_arm']} arm was already adopted")
        info = pair["arms"][arm]
        if info["status"] != "done" or not info["patch_path"] or not Path(info["patch_path"]).is_file():
            raise paired.PairedError(f"the {arm} arm has no result to adopt")
        patch = Path(info["patch_path"]).read_text()
        if not patch.strip():
            raise paired.PairedError(f"the {arm} arm changed nothing")
        apply(worktree_for(key), patch, f"{key}: from paired run {pair_id} ({'Pokepod harness' if arm == 'harness' else 'Claude Code'} arm)")
        self._store.set_adopted(pair_id, arm, key)
        return self._store.get(pair_id)


def _sum_streams(streams: list[dict]) -> dict:
    cost = [s["cost_usd"] for s in streams if s.get("cost_usd") is not None]
    return {"turns": sum(s.get("turns", 0) for s in streams), "tool_calls": sum(s.get("tool_calls", 0) for s in streams),
            "cost_usd": round(sum(cost), 4) if cost else None}
