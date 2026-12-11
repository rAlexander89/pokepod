"""`pokepod` command: link and check internal repos and Jira boards, and run the workflow shell.

Each command translates its arguments into calls on the use cases the composition root provides.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shlex
import sqlite3
import sys
import time
from pathlib import Path

from pokepod.application.board.status import board_status
from pokepod.application.settings import RepoSettings, Settings
from pokepod.bootstrap import (
    CONFIG_FORMAT_VERSION, PLUGIN_API_VERSION, Container, NewerDatabase, NotCurrent, core_version, installed_names,
    install_home, load_for_config, plugin_namespaces, reinstall_disk, running_entry, started_apps,
    upgrade, upgrade_config, workspace_config, write_lock,
)
from pokepod.domain.board.errors import BoardError
from pokepod.domain.delivery.roles import REFINEMENT_STAGES  # noqa: F401
from pokepod.domain.delivery.routing import route
from pokepod.domain.execution.agent_run import AgentRunRequest
from pokepod.domain.execution import evals
from pokepod.domain.execution.evals import EvalError
from pokepod.domain.execution.model import CLAUDE_CODE_ACCESS_ALLOWS, Message, ModelRequest, ProviderNotAllowed
from pokepod.application.workspace.claude_access import NotAllowed
from pokepod.domain.workspace import claude_access, commands, setup_steps
from pokepod.domain.workspace.config import BOARD_PROVIDERS, BotsConfig, Config, ConfigError
from pokepod.application.delivery.publish import PublishBlocked


def _cfg_path(args) -> Path:
    given = getattr(args, "config", None)
    return Path(given) if given else Container.default_config_path()


def _db_path(args) -> Path:
    given = getattr(args, "db", None)
    return Path(given) if given else install_home.db_path()


def _container(args) -> Container:
    return Container(_db_path(args), _cfg_path(args))


def cmd_link_repo(args) -> int:
    container = _container(args)
    c = container.config()
    if c.add_repo(args.name, args.repo_path):
        container.save_config(c)
        print(f"linked repo {args.name} at {c.repos[-1].path}")
        _offer_apps(container, sys.stdin.isatty())
        _scout_on_attach(container, sys.stdin.isatty())  # the same step the Links page and `pokepod init` take
    else:
        print(f"repo {args.name} already linked")
    return 0


def cmd_link_board(args) -> int:
    container = _container(args)
    c = container.config()
    ref, label = container.vet_board(args.ref, args.label or "")
    if c.add_board(args.provider, ref, label):
        container.save_config(c)
        print(f"linked {args.provider} board {ref}" + (f" ({label})" if label else "")
              + ". Sync now reads only the sprints on linked boards.")
    else:
        print(f"{args.provider} board {ref} already linked")
    return 0


def cmd_unlink(args) -> int:
    container = _container(args)
    c = container.config()
    if args.kind == "repo":
        removed = c.remove_repo(args.ref)
    else:
        removed = c.remove_board(args.kind, args.ref)
    if removed:
        container.save_config(c)
        print(f"unlinked {args.kind} {args.ref}")
        return 0
    print(f"{args.kind} {args.ref} is not linked", file=sys.stderr)
    return 1


def cmd_list(args) -> int:
    c = _container(args).config()
    if not c.repos and not c.boards:
        print("nothing linked yet. With no board linked, sync reads every open sprint you are in.")
        return 0
    for r in c.repos:
        print(f"repo   {r.name:<12} {r.path}")
    for b in c.boards:
        label = f"  ({b.label})" if b.label else ""
        print(f"board  {b.provider:<6} {b.ref}{label}")
    return 0


def cmd_check(args) -> int:
    container = _container(args)
    c = container.config()
    jira = container.issue_reader()
    failures = 0
    for r in c.repos:
        res = container.check_repo(r)
        failures += not res.ok
        print(f"{'ok  ' if res.ok else 'FAIL'} repo  {r.name}: {res.detail}")
    for b in c.boards:
        res = container.check_board(b, jira)
        failures += not res.ok
        print(f"{'ok  ' if res.ok else 'FAIL'} board {b.provider} {b.ref}: {res.detail}")
    if not c.repos and not c.boards:
        print("nothing linked to check")
    return 1 if failures else 0


def cmd_run(args) -> int:
    out = Container(Path(args.db), _cfg_path(args)).workflows().start(args.thread, args.request)
    _print_run(out)
    return 0


def format_audit(rows, largest) -> str:
    if not rows:
        return "no model calls recorded yet"
    lines = [
        f"{'agent':<16}{'calls':>7}{'avg in':>10}{'avg out':>10}{'total in':>12}{'total out':>12}{'cache hit':>11}",
    ]
    for a in rows:
        lines.append(
            f"{a.agent:<16}{a.calls:>7}{a.avg_input:>10.0f}{a.avg_output:>10.0f}"
            f"{a.total_input:>12}{a.total_output:>12}{a.cache_hit_ratio:>10.0%}"
        )
    if largest:
        lines.append("")
        lines.append("largest calls (input + output):")
        for r in largest:
            lines.append(
                f"  {r['agent']:<14} {r['ticket'] or '-':<12} {r['model']:<22} "
                f"in {r['input_tokens']:>7}  out {r['output_tokens']:>6}"
            )
    return "\n".join(lines)


def cmd_usage(args) -> int:
    container = _container(args)
    ledger = container.usage_log()
    if args.backfill:
        recorded, missing = container.backfill_usage()
        print(f"backfilled {recorded} run(s) from their logs; {missing} have no token count")
    print(format_audit(ledger.audit(), ledger.largest_calls()))
    return 0


def _eval_cmd(fn):
    """An eval command gets the container, an open session and the settings for the linked repo."""
    def wrapper(args) -> int:
        container = _container(args)
        s = _settings_for(args, container)
        with container.session() as sess:
            return fn(args, container, sess, s)
    return wrapper


@_eval_cmd
def cmd_eval_add(args, container, sess, s) -> int:
    try:
        if args.from_issue_file:
            raw = _load_json(args.from_issue_file)
            files = raw.get("tests") or []
            test_cmd = args.test_cmd or f"{shlex.quote(args.python)} -W ignore -m pytest -q -p no:cacheprovider " + " ".join(
                shlex.quote(f) for f in files)
            fields = dict(title=raw["title"], brief=raw.get("body") or raw["title"], start=raw["start"],
                          check="tests" if files else "judge", test_cmd=test_cmd if files else "", nature=args.nature,
                          hidden={"commit": raw["fix"], "files": files} if files else None)
            source = f"issue {raw['issue']}"
        else:
            if not (args.title and args.start):
                print("error: give --title and --start, or --from-issue-file", file=sys.stderr)
                return 2
            brief = Path(args.brief_file).read_text() if args.brief_file else (args.brief or "")
            fields = dict(title=args.title, brief=brief, start=args.start, check="tests" if args.test_cmd else "judge",
                          test_cmd=args.test_cmd or "", nature=args.nature)
            source = "typed"
        case_id = sess.eval_lab(s).add_case(source, **fields)
    except (EvalError, KeyError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"case {case_id} added")
    return 0


@_eval_cmd
def cmd_eval_list(args, container, sess, s) -> int:
    cases = sess.eval_store.cases()
    results = sess.eval_store.results()
    for c in cases:
        n = sum(1 for r in results if r["case_id"] == c["id"])
        print(f"{c['id']:>3}  {c['check']:<5}  {n:>3} run(s)  {c['nature']:<12} {c['title'][:60]}")
    print(f"\n{len(cases)} case(s), {len(results)} run(s)")
    return 0


@_eval_cmd
def cmd_eval_run(args, container, sess, s) -> int:
    lab = sess.eval_lab(s, access=container.config().model.claude_code_access)
    ids = args.case or [c["id"] for c in sess.eval_store.cases()]
    if not ids:
        print("error: no cases; add some with `pokepod eval add`", file=sys.stderr)
        return 2
    dev_prompt = Path(args.dev_prompt_file).read_text() if args.dev_prompt_file else None
    plan = lab.plan(ids, args.repeat, args.variant)
    cost = ("no earlier run of this variant to estimate from" if plan["per_run"] is None
            else f"about {plan['per_run']:,} tokens per run, {plan['total']:,} in all, from earlier runs")
    print(f"{plan['runs']} run(s) of dev as {args.variant!r}: {cost}.")
    print("Each run uses your model tokens. Nothing on your board or branches is touched.")
    if not args.yes:
        try:
            go = _ask("Go ahead? [y/N]", "n").lower() in ("y", "yes")
        except EOFError:
            go = False  # nobody to ask: spend nothing
        if not go:
            print("not run")
            return 0
    for _ in range(args.repeat):
        for case_id in ids:
            try:
                out = lab.run(case_id, variant=args.variant, model=args.model or s.model,
                              dev_prompt=dev_prompt, timeout=float(args.timeout))
            except (EvalError, RuntimeError, ProviderNotAllowed) as e:
                print(f"case {case_id}: {e}", file=sys.stderr)
                continue
            verdict = {True: "passed", False: "failed", None: "not checked"}[out["passed"]]
            print(f"case {case_id}: {verdict}, {evals.spent(out['tokens']):,} tokens, {out['seconds']:.0f}s")
    return 0


@_eval_cmd
def cmd_eval_results(args, container, sess, s) -> int:
    results = sess.eval_store.results()
    if not results:
        print("no runs yet")
        return 0
    for row in evals.compare(results):
        rate = "-" if row["pass_rate"] is None else f"{row['pass_rate']:.0%}"
        note = "" if row["enough"] else "  (too few checked runs to say much)"
        words = ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in row["reports"].items() if n)
        print(f"{row['variant']:<20} pass {rate:>4} of {row['checked']} checked  {row['mean_tokens']:>9,} tokens/run"
              f"  {row['runs']} run(s){note}" + (f"  Dev said: {words}" if words else ""))
    if args.against:
        a, b = args.against
        print(f"\nCases both ran: {', '.join(map(str, evals.same_cases(results, a, b))) or 'none'}")
    return 0


@_eval_cmd
def cmd_outcomes(args, container, sess, s) -> int:
    """Look at what git shows of the lines Dev wrote in merged tickets (read-only, local), then print the numbers."""
    tracker = sess.outcomes(s)
    if args.outcomes_cmd == "check":
        print(f"{tracker.check()} check(s) made")
    summary = sess.outcomes_summary()
    if summary is None:
        print("no merged change with a Dev record is followed yet")
        return 0
    print(f"{summary['followed']} change(s) followed, {summary['checked']} checked, {summary['untraced']} not in this repo; "
          f"{summary['unattributable']} of {summary['written']} lines could not be traced")
    for title, rows, key in (("by Dev's note", summary["by_outcome"], "overall"), ("by model", summary["by_model"], "model")):
        for r in rows:
            rate = lambda v: "-" if v is None else f"{v:.0%}"
            print(f"  {title:14} {r[key]:<14} after {r['days']:>2} days: {r['tickets']} change(s), {r['traced']} lines, "
                  f"still there {rate(r['survival'])}, rewritten {rate(r['churn'])}, {r['fixes']} fix commit(s)")
    return 0


@_eval_cmd
def cmd_eval_share(args, container, sess, s) -> int:
    posts = sess.eval_preview()
    if not posts:
        print("nothing to share: no runs, or all of them were shared already")
        return 0
    runs = sum(len(p["runs"]) for p in posts)
    print("This is exactly what would be sent, and all of it. No name, no sign-in, no task or prompt text:\n")
    print(json.dumps(posts[0] if len(posts) == 1 else posts, indent=2))
    if not s.telemetry_endpoint:
        print("\nNo server address is set, so there is nowhere to send it.", file=sys.stderr)
        return 2
    print(f"\n{runs} run(s) to {s.telemetry_endpoint.rstrip('/')}/evals. They will be listed publicly on pokepod.ai/data.")
    if not args.yes:
        try:
            go = _ask("Share them? [y/N]", "n").lower() in ("y", "yes")
        except EOFError:
            go = False
        if not go:
            print("not shared")
            return 0
    try:
        sent = sess.share_evals(s)
    except EvalError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"shared {sent} run(s)")
    return 0


@_eval_cmd
def cmd_paired_run(args, container, sess, s) -> int:
    from pokepod.domain.execution import paired
    lab = sess.paired_lab(s, access=container.config().model.claude_code_access)
    try:
        if args.case:
            found = next((c for c in sess.eval_store.cases() if c["id"] == args.case), None)
            if found is None:
                print(f"error: no eval case {args.case}", file=sys.stderr)
                return 2
            fields = dict(source="case", ref=str(found["id"]), title=found["title"], brief=found["brief"], start=found["start"])
            test_cmd = args.test_cmd or found.get("test_cmd") or ""
            args.nature = found.get("nature") or args.nature
        elif args.ticket:
            task = sess.paired_task(args.ticket)
            if task is None:
                print(f"error: no ticket {args.ticket}", file=sys.stderr)
                return 2
            fields = dict(source="ticket", **task)
            fields["start"] = args.start or sess.workspace(s).base_branch()
            from pokepod.bootstrap import _test_command
            test_cmd = args.test_cmd or _test_command(container.config())
        else:
            if not (args.title and args.start):
                print("error: give --ticket KEY, or --title and --start", file=sys.stderr)
                return 2
            brief = Path(args.brief_file).read_text() if args.brief_file else (args.brief or args.title)
            fields = dict(source="typed", ref="", title=args.title, brief=brief, start=args.start)
            test_cmd = args.test_cmd or ""
        print("A paired run works the task twice, once with Pokepod's agents and once with plain Claude Code, so it costs about double a")
        print("normal run. At most 2 agents are live, one per path. Neither pushes, opens a pull request or comments anywhere.")
        if not args.yes:
            try:
                go = _ask("Go ahead? [y/N]", "n").lower() in ("y", "yes")
            except EOFError:
                go = False
            if not go:
                print("not run")
                return 0
        pair_id = lab.create(nature=args.nature, app=args.app or "", test_cmd=test_cmd, timeout=float(args.timeout),
                             token_cap=int(args.token_cap), **fields)
        print(f"paired run {pair_id} started; both paths are running now")
        pair = lab.run(pair_id, model=args.model or s.model, parallel=not args.one_at_a_time)
    except (paired.PairedError, RuntimeError, ProviderNotAllowed) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"paired run {pair_id}: {pair['status']}. Judge it blind with `pokepod eval paired show {pair_id}` "
          f"then `pokepod eval paired verdict {pair_id} A|B|equal`")
    return 0 if pair["status"] == "done" else 1


@_eval_cmd
def cmd_paired_list(args, container, sess, s) -> int:
    from pokepod.domain.execution import paired
    pairs = sess.paired_store.all()
    for p in pairs:
        print(f"{p['id']:>3}  {p['status']:<8} {p['verdict'] or '-':<8} {p['nature']:<12} {p['title'][:60]}")
    t = paired.summary(pairs)
    print(f"\n{len(pairs)} paired run(s). Harness won {t['harness']}, plain Claude Code won {t['naked']}, equal {t['equal']}, "
          f"not judged {t['undecided']}. Tokens, harness over plain: {t['cost_ratio'] if t['cost_ratio'] is not None else '-'}; "
          f"time: {t['time_ratio'] if t['time_ratio'] is not None else '-'}" + ("" if t["enough"] else "  (too few judged runs to say much)"))
    return 0


@_eval_cmd
def cmd_paired_show(args, container, sess, s) -> int:
    pair = sess.paired_store.get(args.id)
    if pair is None:
        print(f"error: no paired run {args.id}", file=sys.stderr)
        return 2
    print(f"#{pair['id']} {pair['title']}  [{pair['status']}] {pair['note']}")
    if not pair["verdict"] and pair["status"] == "done":
        print("Blind: which is the harness is hidden until you give a verdict. Metrics and summaries are hidden too.\n")
        for label in ("A", "B"):
            arm = pair["arms"].get(pair["labels"][label], {})
            m = arm.get("metrics") or {}
            print(f"== {label}: {m.get('files_changed', 0)} file(s), +{m.get('lines_added', 0)} -{m.get('lines_removed', 0)}, "
                  f"tests {m.get('tests_passed')}, independent check {m.get('judge')}")
            if args.patch and arm.get("patch_path"):
                print(Path(arm["patch_path"]).read_text())
        print(f"\n`pokepod eval paired verdict {pair['id']} A|B|equal [--score-a N --score-b N] [--reason TEXT]`")
        return 0
    for name, arm in pair["arms"].items():
        m = arm.get("metrics") or {}
        print(f"== {name} ({next((k for k, v in pair['labels'].items() if v == name), '?')}): {arm['status']} " + (
            f"{m.get('tokens_total', 0):,} tokens, ${m.get('cost_usd') or 0:.2f}, {m.get('seconds', 0):.0f}s, {m.get('turns', 0)} turns, "
            f"tests {m.get('tests_passed')}, check {m.get('judge')}, +{m.get('lines_added', 0)} -{m.get('lines_removed', 0)}" if m else arm.get("error", "")))
    print(f"verdict: {pair['verdict'] or 'none yet'}  {pair['verdict_reason']}")
    return 0


@_eval_cmd
def cmd_paired_verdict(args, container, sess, s) -> int:
    from pokepod.domain.execution import paired
    try:
        pair = sess.paired_lab(s).give_verdict(args.id, args.choice, args.reason or "", {"A": args.score_a, "B": args.score_b})
    except paired.PairedError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"verdict saved: {pair['verdict']}. A was the {pair['labels']['A']}, B was the {pair['labels']['B']}.")
    return 0


@_eval_cmd
def cmd_paired_export(args, container, sess, s) -> int:
    from pokepod.domain.execution import paired
    print(json.dumps(paired.export(sess.paired_store.all()), indent=2))
    return 0


@_eval_cmd
def cmd_paired_adopt(args, container, sess, s) -> int:
    from pokepod.domain.execution import paired
    try:
        sess.adopt_paired(s, args.id, args.arm, args.ticket)
    except (paired.PairedError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"the {args.arm} result was applied to {args.ticket}'s checkout; the other is kept")
    return 0


def cmd_route(args) -> int:
    labels = {"hotfix"} if args.hotfix else set()
    with _container(args).session() as s:
        mapping = s.queries.status_to_stage()
    d = route(args.status, labels, mapping)
    print(f"action: {d.action}\nowner:  {d.owner or '-'}\nwhy:    {d.reason}")
    return 0


def cmd_workflow(args) -> int:
    """Print the workflow as the code defines it: stages in order, who runs each, and the moves out of each."""
    import json
    from pokepod.application.delivery import workflow
    print(workflow.text() if args.text else json.dumps(workflow.describe(), indent=2))
    return 0


def cmd_sync(args) -> int:
    container = _container(args)
    try:
        with container.session() as s:
            result = s.sync.sync_file(Path(args.from_file), container.clock)
    except BoardError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    summary = ", ".join(f"{k}={v}" for k, v in sorted(result.counts.items()))
    print(f"synced: {summary or 'nothing to change'}")
    for problem in result.problems:
        print(f"warning: {problem}", file=sys.stderr)
    return 0


def _print_tickets(rows) -> None:
    current = None
    for r in rows:
        stage = r["stage"] or "(unmapped)"
        if stage != current:
            print(f"\n{stage}")
            current = stage
        print(f"  {r['key']:<12} {r['jira_status']:<20} {r['summary']}")


def cmd_board(args) -> int:
    with _container(args).session() as s:
        rows = s.queries.active_board()
        if not rows:
            print("no tickets in the active sprint (run `pokepod sync` first)")
        _print_tickets(rows)
        for b in s.queries.unmapped_stages():
            print(f"blocked: {b['project_key']} stage {b['stage']!r}: {b['reason']}", file=sys.stderr)
    return 0


def cmd_backlog(args) -> int:
    with _container(args).session() as s:
        rows = s.queries.backlog()
    if not rows:
        print("the backlog is empty (run `pokepod sync` with a backlog payload first)")
    _print_tickets(rows)
    return 0


def _ask(prompt: str, default: str = "") -> str:
    shown = f"{prompt} [{default}]: " if default else f"{prompt}: "
    return input(shown).strip() or default


LOCAL_ONLY = "local"  # plain git with no hosted remote: the one choice that needs no plugin


def source_control_options(container) -> list[str]:
    """Every source control the user can choose: the installed ones, then the core's built-in ones still in use,
    then local git. Nothing is preselected."""
    return container.source_control_options()


def _source_control(c, interactive: bool, options: list[str], forge: str | None, host: str | None
                    ) -> tuple[str, str, str]:
    """Ask where the repo's code is hosted. Returns (forge, host, remote). Nothing is chosen for the user."""
    if not interactive:
        if not forge:
            raise ConfigError("choose a source control with --forge (one of: " + ", ".join(options) + ")")
        if forge not in options:
            raise ConfigError(f"{forge!r} is not an option; choose one of: " + ", ".join(options))
    else:
        print(f"\nWhere is the source control for {c.path}?")
        for i, name in enumerate(options, 1):
            print(f"  {i}. {name}")
        picked = _ask(f"Choose 1-{len(options)}", "")
        if not picked.isdigit() or not 1 <= int(picked) <= len(options):
            raise ConfigError(f"{picked!r} is not one of the numbers above")
        forge = options[int(picked) - 1]
    if forge == LOCAL_ONLY:
        return forge, "", ""
    if forge == "gitlab":
        host = host or (_ask("GitLab host (for example git.example.com)", "") if interactive else "")
        if not host:
            raise ConfigError("a GitLab source control needs its host (--host)")
    else:
        host = ""
    remote = c.remote or (_ask("Org/repo it pushes to (owner/name)", "") if interactive else "")
    if not remote:
        raise ConfigError(f"{c.path} has no remote; give its org/repo, or choose {LOCAL_ONLY}")
    return forge, host, remote


class _Init:
    """What the steps of `pokepod init` share: the container, the arguments, and whether a person is at the terminal."""

    def __init__(self, args):
        self.args = args
        self.container = _container(args)
        self.path = _cfg_path(args)
        self.interactive = sys.stdin.isatty()
        self.service = self.container.setup_service()

    def open(self, step_id: str) -> bool:
        """False, with a line saying so, when the step is already done: running init again changes nothing it need not."""
        state = next(x for x in self.service.statuses() if x.step.id == step_id)
        if state.state == setup_steps.DONE:
            print("  Already done.")
            return False
        if state.reason:
            print(f"  Needs attention: {state.reason}")
        return True


def _init_machine(ctx: _Init) -> int | None:
    if not ctx.open("machine"):
        return None
    if ctx.container.claude_access().apply_default():  # a new install that can run Claude Code: on, and said so (issue 130)
        print(f"  Claude Code is installed and signed in, so Claude Code access is on. {CLAUDE_CODE_ACCESS_ALLOWS}")
        print("  Turn it off any time: `pokepod model set --disable-claude-code`.")
    if not ctx.interactive:
        print("  Run `pokepod doctor` to check this machine.")
        return None
    result = ctx.service.check("machine")
    for status, name, detail in (result.lines if result else ()):
        print(f"  {status:<5} {name}: {detail}")
    return None


def _init_jira(ctx: _Init) -> int | None:
    # The Atlassian MCP lives in the Claude session, so the user connects it there.
    if ctx.container.config().boards and not ctx.args.mcp_connected and ctx.open("jira"):
        return None
    print("  In Claude Code, connect the Atlassian (Jira) MCP and sign in with your Atlassian account.")
    print("  Then ask Claude to confirm the connection.")
    if not ctx.args.mcp_connected:
        if not ctx.interactive:
            print("Re-run with --mcp-connected once the MCP is connected.", file=sys.stderr)
            return 2
        if _ask("Is the Atlassian MCP connected? (y/n)", "n").lower() not in ("y", "yes"):
            print("Connect the MCP, then run `pokepod init` again.")
            return 0
    return None


def _init_repos(ctx: _Init) -> int | None:
    args, container, interactive = ctx.args, ctx.container, ctx.interactive
    if args.pick is None and not args.root and container.config().repos and not ctx.service.statuses()[2].reason:
        print("  Already done.")
        return None
    roots = args.root
    if not roots:
        if not interactive:
            print("Pass --root FOLDER to say where your code lives.", file=sys.stderr)
            return 2
        roots = [_ask("Folder where you keep your code", "~/code")]
    candidates = container.repo_finder.suggest([Path(r) for r in roots])
    if not candidates:
        print("No git repositories found under " + ", ".join(roots) + ".")
        return 0

    print("\nRepos found, most worked on first:")
    for i, c in enumerate(candidates, 1):
        remote = c.remote or "(no origin)"
        print(f"  {i:>2}. {c.name:<20} {remote:<32} your commits: {c.my_commits}  {c.path}")

    picks = args.pick
    if picks is None:
        if not interactive:
            print("Re-run with --pick 1,2,... to choose repos to link.")
            return 0
        picks = _ask("Which repos do you work on? (numbers, comma-separated)", "")
    chosen: list[int] = []
    for token in picks.replace(" ", "").split(","):
        if not token:
            continue
        if not token.isdigit() or not 1 <= int(token) <= len(candidates):
            print(f"error: {token!r} is not one of the numbers above", file=sys.stderr)
            return 2
        chosen.append(int(token))
    if not chosen:
        print("Nothing picked. Run `pokepod init` again when you're ready.")
        return 0

    # Link them, with where each one's code is hosted.
    cfg = container.config()
    for n in chosen:
        c = candidates[n - 1]
        name = c.name
        if interactive:
            name = _ask(f"Name for {c.path}", c.name)
        forge_name, host, remote = _source_control(c, interactive, source_control_options(container),
                                                   args.forge, args.host)
        if cfg.add_repo(name, c.path, remote, forge=forge_name, host=host):
            where = "local git only" if forge_name == LOCAL_ONLY else f"{forge_name}"
            print(f"linked {name} at {c.path} -> {where}{' ' + remote if remote else ''}")
        else:
            print(f"{name} is already linked")
    try:
        container.save_config(cfg)
    except OSError as e:
        print(f"error: could not save {ctx.path}: {e}", file=sys.stderr)
        return 2
    return None


def _init_commands(ctx: _Init) -> int | None:
    if not ctx.open("commands"):
        return None
    have = ctx.container.project_commands()
    print(f"  Test command found in your repo: {have['found'] or 'none'}.")
    if not ctx.interactive:
        print("  Set it with `pokepod config set agents.test_cmd ...`, or on the Commands step in the web app.")
        return None
    typed = _ask("Test command (enter keeps what was found)", have["found"] or "")
    if typed:
        ctx.container.set_project_commands(test_cmd=typed)
    ctx.service.confirm("commands")
    return None


def _init_apps(ctx: _Init) -> int | None:
    if not ctx.open("apps"):
        return None
    _offer_apps(ctx.container, ctx.interactive)  # a repo with several apps is never left unconfigured silently
    _scout_on_attach(ctx.container, ctx.interactive)
    if not ctx.interactive:
        print("  Run `pokepod app find` in a terminal, or open Apps in Settings (/settings/apps).")
    return None


def _scout_on_attach(container, interactive: bool) -> None:
    """The Apps step: the environment scout looks at each app, and the step says what it found and what only the person can
    supply. Nothing is saved or changed by it."""
    try:
        apps = container.scout_apps()
        if apps and not container.config().agents.scout_on_attach:
            print("  The environment scout is set not to run by itself. `pokepod scout run` runs it.")
            return
        if apps and not interactive:  # a script cannot wait on the scout, and a background thread would die with this process
            print("  Run `pokepod scout run` to let the environment scout look at how your apps are run.")
        if not apps or not interactive:
            return
        print("\n  The environment scout is looking at how your apps are run (it starts each in a scratch checkout) ...")
        for app in apps:
            result = container._scout().run(app, "attach")
            print(f"  {result['summary']}")
            for ask in result.get("asks", []):
                print(f"    needs you: {ask}")
    except Exception as e:  # the scout is an extra: init goes on without it
        print(f"  (the scout could not run: {e})")


def _init_agent_commands(ctx: _Init) -> int | None:
    container, interactive = ctx.container, ctx.interactive
    if getattr(ctx.args, "enable_claude_code", False):  # an explicit yes given on the command line
        try:
            container.claude_access().set(True)
            print("Claude Code access is on.")
        except NotAllowed as e:
            print(str(e), file=sys.stderr)
    else:
        _offer_claude_code_access(container, interactive=interactive)
    print("  Which commands each role may run is off until you allow it: Settings > Agent commands.")
    if interactive:
        c_ = container.config()
        if not c_.bots.enabled:
            result = container.bots.setup_interactive(c_.bots.domain or "example.com")
            if result:
                c_.bots = BotsConfig(**result)
                container.save_config(c_)
    return None


def _init_automation(ctx: _Init) -> int | None:
    if not ctx.open("automation"):
        return None
    print("  manual: nothing starts by itself.  autopilot: you start research, approve the plan and dispatch; the rest runs.")
    if not ctx.interactive:
        print("  Choose in the web app (Setup, step 7) or Settings. Until then nothing changes.")
        return None
    answer = _ask("How automatic? (manual / autopilot)", "manual").lower()
    if answer in ("manual", "autopilot"):
        ctx.container.set_automation(answer)
        ctx.service.confirm("automation")
    return None


def _init_integrations(ctx: _Init) -> int | None:
    if not ctx.open("integrations"):
        return None
    c = ctx.container.config()
    print(f"  Enabled: {', '.join(c.enabled_plugins()) or 'none'}. Turn one on with `pokepod plugins enable NAME`, then `pokepod upgrade`.")
    if ctx.interactive:
        ctx.service.confirm("integrations")
    return None


def _init_sharing(ctx: _Init) -> int | None:
    if not ctx.open("sharing"):
        return None
    print("  Optional: share counts of tokens and finished work (no code, no ticket text) with pokepod.ai. Off until you say yes.")
    if not ctx.interactive:
        print("  Choose in the web app (Setup, step 9) or at /telemetry.")
        return None
    answer = _ask("Share? (yes / private / no / enter = decide later)", "").lower()
    if answer in ("yes", "private", "no"):
        ctx.container.set_telemetry_consent(answer != "no", public=answer == "yes")
    return None


def _init_summary(ctx: _Init) -> int | None:
    snap = ctx.service.snapshot()
    for x in snap["statuses"][:-1]:
        costs = f"  ({x.step.skip_costs})" if x.state in (setup_steps.NOT_STARTED, setup_steps.ATTENTION) and x.step.skip_costs else ""
        print(f"  {x.state:<16} {x.step.title}{costs}")
    print(f"\nSetup: {snap['done']} of {snap['total']} done. Run `pokepod init` again, or Run setup again in Settings, to finish.")
    print("Next: `pokepod upgrade`, start the app (see the README), then press Sync from Jira on the Board.")
    print("`pokepod doctor` checks this machine.")
    return None


# One handler per step of the shared definition: the web stepper reads the same list, so the two cannot drift.
INIT_STEPS = {"machine": _init_machine, "jira": _init_jira, "repos": _init_repos, "commands": _init_commands,
              "apps": _init_apps, "agent_commands": _init_agent_commands, "automation": _init_automation,
              "integrations": _init_integrations, "sharing": _init_sharing, "summary": _init_summary}


def cmd_init(args) -> int:
    ctx = _Init(args)
    for n, step in enumerate(setup_steps.STEPS, 1):
        print(f"\nStep {n} of {len(setup_steps.STEPS)}: {step.title}\n  {step.why}")
        code = INIT_STEPS[step.id](ctx)
        if code is not None:
            return code
    return 0


def _show_candidates(found: list[dict]) -> None:
    for i, c in enumerate(found, 1):
        mark = "  " if not c["concerns"] or c.get("docs") else "! "
        print(f"  {mark}{i}. {c['command']}")
        print(f"       from {c['source']}: {c['note']}")
        if c.get("docs"):
            print(f"       {c['docs']['source']} says: {c['docs']['sentence']}")
        if c.get("docs_broken"):
            print(f"       does not work on its own ({c['docs_broken']['source']}): {c['docs_broken']['sentence']}")
        for r in c.get("checks", []):
            print(f"       [{'ok' if r['state'] == 'met' else 'needs a fix'}] {r['label']}" + (f": {r['fix']}" if r["fix"] else ""))


def _offer_apps(container, interactive: bool) -> int:
    """After a repo is linked: a repo with several apps is never left unconfigured silently. A single-app repo gets the one
    command flow, as before."""
    if container.apps_unset():
        return _set_up_apps(container, interactive)
    if interactive and not container.config().agents.app_cmd.strip():
        return _set_up_app(container, True)
    return 0


def _set_up_apps(container, interactive: bool) -> int:
    """The repo holds several apps and none is set up. Show them, and do not finish until the person has saved at least one
    (started, shown, confirmed), said there is no app Pokepod can test (saved), or skipped it for now (which leaves "Apps: not
    set up" on the Settings checklist). Each app's sign-in and where its feature lives are asked while it is on screen."""
    found = container.apps_unset()
    print(f"\nThis repo holds {len(found)} apps, and QA does not open any of them until at least one is set up: a guess "
          "could be the wrong app, and a check on it would look like a pass.")
    for i, a in enumerate(found, 1):
        print(f"  {i}. {a['name']}  ({a['root'] or 'repo root'})  {a['command']}")
    if not interactive:
        print(f"Apps: not set up ({len(found)} found). Run `pokepod app find` in a terminal, or open /settings/apps#set-up.")
        return 0
    try:
        return _choose_apps(container, found)
    except EOFError:  # the terminal went away: that is "skip for now", said out loud, not a silent finish
        container.skip_apps_setup()
        print("\nNo answer: skipped for now. Apps stay \"not set up\" on the Settings checklist.")
        return 0


def _choose_apps(container, found: list[dict]) -> int:
    saved, empty = [], 0
    while True:
        answer = _ask("Which app to set up? (a number; n = this repo has no app Pokepod can test; s = skip for now"
                      + ("; d = done" if saved else "") + ")", "").strip().lower()
        if answer in ("d", "done") and saved:
            print(f"Saved {len(saved)} app{'s' if len(saved) != 1 else ''}: {', '.join(saved)}.")
            return 0
        if answer in ("n", "no"):
            container.skip_browser_checks()
            print("Saved: this repo has no app Pokepod can test. QA will not flag UI tickets over it.")
            return 0
        if answer in ("s", "skip") or (not answer and empty >= 1):
            container.skip_apps_setup()
            print("Skipped for now. Apps stay \"not set up\" on the Settings checklist, and QA opens no app until you set one up.")
            return 0
        if not answer:
            empty += 1
            print("This is not finished: pick an app, n, or s.")
            continue
        if not answer.isdigit() or not 1 <= int(answer) <= len(found):
            print("That is not one of the numbers above.")
            continue
        app = found[int(answer) - 1]
        if app["name"] in saved:
            print("That one is saved already.")
            continue
        route = _ask(f"Where in {app['name']} do you see a change? A route such as /calculators (enter to skip)", "").strip()
        print(f"Starting `{app['command']}` (up to a minute) ...")
        result = container.prove_app(app["command"], route=route)
        if not result["ok"]:
            print(result["message"], file=sys.stderr)
            print("Pick another app, or n / s.")
            continue
        print(f"{app['name']} answered at {result['url']} and its pages rendered.")
        print(f"First screenshot: {result['screenshot']}" if result["screenshot"] else "No screenshot: no browser could be started.")
        if _ask("Is this your app? (y/n)", "n").lower() not in ("y", "yes"):
            print("Not saved.")
            continue
        email = _ask("How do you sign in locally? Name of the environment variable that holds the test email (enter for none)", "").strip()
        password = _ask("Name of the variable that holds the test password (enter for none)", "").strip() if email else ""
        needs = [n.strip() for n in _ask("Does it need cloud credentials, a login, or a database? (cloud, login, database; enter for none)", "").replace(",", " ").split()]
        try:
            container.upsert_app({**app, "route": route, "email_env": email, "password_env": password, "needs": needs})
        except ValueError as e:
            print(f"Not saved: {e}", file=sys.stderr)
            continue
        saved.append(app["name"])
        print(f"Saved {app['name']}. More? Pick another number, or d when done.")


def _set_up_app(container, interactive: bool) -> int:
    """Find the commands that might start the repo's app, let the person pick one, start it to prove it answers, show the
    first screenshot and ask. Nothing is saved until the app answered and the person said yes."""
    choices = container.app_choices()
    if not choices["repo"]:
        print("Link a repo first, then run `pokepod app find`.")
        return 1
    found = choices["candidates"]
    print(f"\nStarting the app of {choices['repo']}, so agents can look at it in a browser.")
    if found:
        print("Commands found, the likeliest first ('!' marks one that needs credentials or starts a whole stack, unless the repo's own instructions name it):")
        _show_candidates(found)
    else:
        print("No start command found in the repo's scripts, Makefile or compose files.")
    if not interactive:
        print("Run `pokepod app find` in a terminal to choose and try one, or `pokepod config set agents.app_cmd ...`.")
        return 0
    tried: set[str] = set()
    while True:
        answer = _ask("Which one starts your app? (a number, your own command, s = no app to start, enter = decide later)", "")
        if not answer:
            print("Left as it is. `pokepod app find` picks this up again.")
            return 0
        if answer.lower() == "s":
            container.skip_browser_checks()
            print("Saved: browser checks are off for this repo, and QA will not flag UI tickets over a missing app.")
            return 0
        command = found[int(answer) - 1]["command"] if answer.isdigit() and 1 <= int(answer) <= len(found) else answer
        if command in tried:
            print("That one was tried already.")
            continue
        tried.add(command)
        print(f"Starting `{command}` (up to a minute) ...")
        result = container.prove_app(command)
        if not result["ok"]:
            print(result["message"], file=sys.stderr)
            print("Pick another, or type s to skip browser checks for this repo.")
            continue
        print(f"The app answered at {result['url']}.")
        print(f"First screenshot: {result['screenshot']}" if result["screenshot"] else "No screenshot: no browser could be started.")
        if _ask("Is this your app? (y/n)", "n").lower() in ("y", "yes"):
            container.save_app(command)
            print(f"Saved: agents start the app with `{command}`.")
            return 0
        print("Not saved. Pick another, or type s to skip browser checks for this repo.")


def cmd_app(args) -> int:
    container = _container(args)
    if args.app_cmd == "find":
        if container.apps_unset():
            return _set_up_apps(container, sys.stdin.isatty())
        return _set_up_app(container, sys.stdin.isatty())
    if args.app_cmd == "skip":
        container.skip_browser_checks()
        print("browser checks are off for this repo")
        return 0
    if args.app_cmd == "leftovers":
        left = container.runtime_view()["leftovers"]
        if not left:
            print("no app that Pokepod started is left running")
            return 0
        for r in left:
            print(f"left running: pid {r['pid']} {r['command']}" + (f" (for {r['key']})" if r["key"] else ""))
        print(f"stopped {container.stop_leftovers()} of {len(left)}")
        return 0
    if args.app_cmd == "signin":
        return _sign_in_app(container, args)
    result = container.check_saved_app()
    if result is None:
        print("no app command is saved (browser checks are off, or `pokepod app find` has not been run)")
        return 0
    print(("ok: " if result["ok"] else "FAILED: ") + result["message"], file=sys.stdout if result["ok"] else sys.stderr)
    return 0 if result["ok"] else 1


def _sign_in_app(container, args) -> int:
    """`pokepod app signin NAME`: you sign in once in a real browser (single sign-on and a second factor work there), and QA
    reuses the session. Pokepod never types your password or a code and never prints the session."""
    if not args.name:
        print("which app? `pokepod app signin NAME` (the names are on the Apps page)", file=sys.stderr)
        return 2
    if args.forget:
        print("session forgotten" if container.forget_session(args.name) else "no saved session for that app")
        return 0
    if not sys.stdin.isatty():
        print("run this in a terminal: it opens a browser window for you to sign in", file=sys.stderr)
        return 2
    try:
        done = container.signin_app(args.name, args.url or "")
    except (ValueError, RuntimeError, OSError) as e:
        print(str(e), file=sys.stderr)
        return 1
    print(f"Saved your session for {args.name} ({done['saved']} cookies from {done['address']}). QA reuses it until it expires; "
          f"run this again then, or `pokepod app signin {args.name} --forget` to remove it.")
    return 0


def cmd_scout(args) -> int:
    """`pokepod scout run [app]`: the environment scout looks at each app (or one), prints what it finds, and writes the note
    agents start from. It never changes a saved command."""
    container = _container(args)
    if not container.config().repos:
        print("no repo is linked: run `pokepod link repo` first", file=sys.stderr)
        return 2
    scout = container.scout_desk()
    apps = [a for a in container.scout_apps() if args.app in (None, a["name"])]
    if not apps:
        print("nothing to look at: no app was found in the linked repo" if not args.app else f"no app named {args.app}")
        return 2 if args.app else 0
    if args.scout_cmd == "list":
        for row in scout.view():
            print(f"{row['name']}: {row['summary'] or 'not looked at yet'}" + (" (stale)" if row["stale"] else ""))
        return 0
    code = 0
    for app in apps:
        print(f"scout: looking at {app['name']} ...")
        result = container._scout().run(app, args.trigger)
        print(f"  {result['summary']}")
        for ask in result.get("asks", []):
            print(f"  needs you: {ask}")
        if result.get("outcome") not in ("runs", None):
            code = 1
    return code


def _load_json(path: str):
    import json

    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise SystemExit(f"error: could not read {path}: {e}")


def cmd_outbox(args) -> int:
    container = _container(args)
    try:
        with container.session() as s:
            if args.outbox_cmd == "list":
                print(json.dumps(s.outbox.listing(args.status), indent=2))
            elif args.outbox_cmd == "pending":
                print(json.dumps(s.outbox.pending(), indent=2))
            elif args.outbox_cmd == "plan":
                data = _load_json(args.from_file)
                print(json.dumps(s.outbox.plan(data.get("observations", data)), indent=2))
            elif args.outbox_cmd == "ack":
                print(json.dumps(s.outbox.ack(_load_json(args.from_file)), indent=2))
            elif args.outbox_cmd == "retry":
                s.outbox.retry(args.id)
                print(f"item {args.id} is pending again")
    except BoardError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


def cmd_status(args) -> int:
    container = _container(args)
    with container.session() as session:
        status = board_status(session.queries, time.time())
    run, age, counts = status["last_sync"], status["age_seconds"], status
    if run is None:
        print("never synced: run the sync from your Claude session, then `pokepod sync`")
    else:
        age_text = "unknown" if age is None else f"{age // 3600}h {age % 3600 // 60}m ago"
        print(f"last sync: {run['kind']} {run['status']}, {age_text}")
        if run["status"] == "failed":
            print(f"  error: {run['error']}")
        elif age is not None and age > 24 * 3600:
            print("  stale: run a sync from your Claude session")
    print(f"active sprint: {counts['active_tickets']} tickets; backlog: {counts['backlog_tickets']} tickets")
    for f in counts["flagged"]:
        print(f"flagged: {f['key']} {f['flags']}")
    for u in counts["unmapped_stages"]:
        print(f"blocked: {u['project_key']} stage {u['stage']!r}: {u['reason']}")
    unset = container.apps_unset()
    if unset:
        waiting = container.apps_waiting()
        print(f"apps: not set up ({len(unset)} found: {', '.join(a['name'] for a in unset)}); QA opens none of them"
              + (f"; {waiting} ticket{'s' if waiting != 1 else ''} waiting" if waiting else "")
              + ". Set them up at /settings/apps#set-up")
    return 0


def cmd_pickup(args) -> int:
    with _container(args).session() as s:
        plan = s.pickup().plan(apply=args.apply)
    print(json.dumps(plan.to_dict(), indent=2))
    if not args.apply:
        print("dry run: nothing was moved. Re-run with --apply to move the picked tickets.", file=sys.stderr)
    return 0


def cmd_move(args) -> int:
    try:
        with _container(args).session() as s:
            s.tickets.move_stage(args.key, args.stage, args.actor, args.reason)
    except BoardError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"{args.key} -> {args.stage}")
    return 0


def cmd_flag(args) -> int:
    try:
        with _container(args).session() as s:
            if args.clear:
                s.tickets.clear_flag(args.key, args.flag, args.actor)
                print(f"cleared {args.flag} on {args.key}")
            else:
                s.tickets.set_flag(args.key, args.flag, args.actor, args.reason or "")
                print(f"flagged {args.key} {args.flag}")
    except BoardError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


def cmd_sprints(args) -> int:
    with _container(args).session() as s:
        for sp in s.queries.sprints(args.state):
            print(f"{sp['state']:<7} {sp['id']:<8} {sp['name']}")
    return 0


def cmd_kill(args) -> int:
    store = _container(args).lifecycle()
    if args.state == "status":
        print("kill switch is", "ON" if store.killed() else "off")
    else:
        store.set_kill(args.state == "on")
        print("kill switch is now", args.state)
    return 0


def cmd_poll(args) -> int:
    container = _container(args)
    jql = os.environ.get("POKEPOD_POLL_JQL", "updated >= -2h ORDER BY updated DESC")
    jira = container.issue_reader()
    pipe = container.trigger_pipeline(
        fetch_changelog=jira.get_issue_changelog, search_keys=lambda: jira.search_keys(jql))
    decisions = pipe.poll()
    if not decisions:
        print("poll skipped (webhooks recent) or nothing new")
    for d in decisions:
        print(f"{d.action:<9} {d.owner or '-':<14} {d.reason}")
    return 0


def cmd_resume(args) -> int:
    out = Container(Path(args.db), _cfg_path(args)).workflows().resume(args.thread, approved=args.approve)
    _print_run(out)
    return 0


def _print_run(out: dict) -> None:
    print("steps:", " -> ".join(out["steps"]))
    print("status:", out["status"])


def cmd_model_status(args) -> int:
    c = _container(args).config()
    m = c.model
    if m.provider == "anthropic-api":
        key_state = (f"{m.api_key_env} is set" if os.environ.get(m.api_key_env)
                     else f"{m.api_key_env} is NOT set")
    elif m.provider == "claude-code":
        key_state = "none; uses this machine's Claude Code login"
    else:
        key_state = "not needed"
    print(f"provider:    {m.provider}")
    print(f"model:       {m.model}")
    if m.provider == "ollama":
        print(f"base url:    {m.base_url}")
    print(f"credentials: {key_state}")
    print(f"claude code: {'enabled on this machine' if m.claude_code_access else 'not enabled'}")
    return 0


def cmd_model_set(args) -> int:
    container = _container(args)
    c = container.config()
    updates = {k: v for k, v in {"provider": args.provider, "model": args.model,
                                 "base_url": args.base_url, "api_key_env": args.api_key_env}.items() if v}
    c.model = dataclasses.replace(c.model, **updates)
    container.save_config(c)
    if args.claude_code_access is not None:
        try:
            container.set_claude_code_access(args.claude_code_access)  # the same call the Settings page makes
        except NotAllowed as e:
            print(str(e), file=sys.stderr)
            return 1
    c = container.config()
    print(f"model set: provider={c.model.provider} model={c.model.model}")
    return 0


CONFIG_KEYS = ("agents.max_concurrent_runs", "agents.max_concurrent.<role>", "agents.app_base_port",
               "agents.parallel_safe_repos", "agents.test_cmd", "agents.install_cmd", "agents.build_cmd", "agents.app_cmd", "agents.app_url", "repos.<name>.commits")


def cmd_config_set(args) -> int:
    """Set a test or app command, or a concurrency setting, the same call the Settings page makes. A role limit above the total is
    lowered to it, and the command says so."""
    container = _container(args)
    c = container.config()
    key, value = args.key, args.value
    if key in ("agents.test_cmd", "agents.install_cmd", "agents.build_cmd", "agents.app_cmd", "agents.app_url"):
        container.set_project_commands(**{key.removeprefix("agents."): value})
        print(f"{key} = {value}")
        return 0
    if key.startswith("repos.") and key.endswith(".commits"):
        try:
            container.set_commit_style(key.removeprefix("repos.").removesuffix(".commits"), value)
        except ConfigError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        print(f"{key} = {value}")
        return 0
    total, per_role = c.agents.max_concurrent_runs, dict(c.agents.max_concurrent)
    safe, port = None, None
    if key == "agents.max_concurrent_runs":
        total = value
    elif key.startswith("agents.max_concurrent."):
        per_role[key.removeprefix("agents.max_concurrent.")] = value
    elif key == "agents.app_base_port":
        port = value
    elif key == "agents.parallel_safe_repos":
        safe = [n.strip() for n in value.split(",") if n.strip()]
    else:
        print(f"error: {key!r} cannot be set here; settable: {', '.join(CONFIG_KEYS)}", file=sys.stderr)
        return 2
    try:
        messages = container.set_concurrency(total, per_role, safe, port)
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    for m in messages:
        print(m)
    print(f"{key} = {value}")
    return 0


def _settings_for(args, container: Container) -> Settings:
    """The settings with this command's choices applied: which repo, where runs go, which model and tests."""
    s = container.settings()
    repos = {r.name: r for r in s.repos}
    if not repos:
        raise SystemExit("error: no internal repo is linked; run `pokepod link repo NAME PATH` first")
    name = getattr(args, "repo", None)
    if name is None:
        if len(repos) > 1:
            raise SystemExit(f"error: several repos are linked; pick one with --repo ({', '.join(sorted(repos))})")
        name = next(iter(repos))
    if name not in repos:
        raise SystemExit(f"error: no linked repo named {name!r}")
    runs = getattr(args, "runs", None)
    return dataclasses.replace(
        s, repos=(repos[name],), runs_dir=Path(runs).resolve() if runs else s.runs_dir,
        model=getattr(args, "model", None) or s.model, test_cmd=getattr(args, "test_cmd", None) or s.test_cmd)


def cmd_agents_tick(args) -> int:
    container = _container(args)
    settings = _settings_for(args, container)
    try:
        with container.session() as s:
            actions = s.passes(settings).plan(dry_run=not args.apply)
    except (ProviderNotAllowed, ValueError, BoardError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(json.dumps(actions, indent=2))
    if not args.apply:
        print("dry run: nothing was run. Re-run with --apply to run these agents.", file=sys.stderr)
    return 0


def cmd_agents_publish(args) -> int:
    container = _container(args)
    settings = _settings_for(args, container)
    try:
        with container.session() as s:
            url = s.publish(settings).open_pull_request(args.key, confirm=args.confirm)
    except (PublishBlocked, BoardError) as e:
        print(f"blocked: {e}", file=sys.stderr)
        return 2
    print(url)
    return 0


def cmd_bots_setup(args) -> int:
    container = _container(args)
    bots = container.bots
    c = container.config()
    domain = args.domain or c.bots.domain or "example.com"
    if args.yes:
        written = bots.write_credentials(bots.credentials_path(),
                                         {r: {"email": bots.account_email(r, domain)} for r in bots.roles})
        print(f"credentials written to {bots.credentials_path()} (new: {', '.join(written) or 'none'})")
        result = {"enabled": True, "domain": domain, "roles": list(bots.roles),
                  "credentials_file": str(bots.credentials_path())}
    else:
        result = bots.setup_interactive(domain)
    if result:
        c.bots = BotsConfig(**result)
        container.save_config(c)
    return 0


def cmd_bots_permissions(args) -> int:
    bots = _container(args).bots
    print("Bots may:")
    for line in bots.allowed:
        print(f"  + {line}")
    print("Bots may not:")
    for line in bots.not_allowed:
        print(f"  - {line}")
    return 0


def cmd_env(args) -> int:
    container = _container(args)
    app = container.local_app
    settings = container.settings()
    state_dir = settings.runs_dir / "envs"
    if args.env_cmd == "status":
        st = app.status(state_dir, args.name or "app")
        print("not running" if not st or not st["running"] else f"running at {st['url']} (pid {st['pid']})")
        return 0
    if args.env_cmd == "down":
        print("stopped" if app.down(args.name or "app", state_dir=state_dir) else "nothing to stop")
        return 0
    repo = _settings_for(args, container).repo_path()
    try:
        st = app.up(args.name or "app", repo=repo, app_cmd=settings.app_cmd, state_dir=state_dir,
                    app_url=settings.app_url)
    except (ValueError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"running at {st['url']} (pid {st['pid']})")
    return 0


def cmd_run_claude(args) -> int:
    container = _container(args)
    c = container.config()
    try:
        result = container.agent_runner(shlex.split(args.gateway_cmd), container.claude_bin()).run(AgentRunRequest(
            worktree=Path(args.worktree), prompt=Path(args.prompt_file).read_text(),
            system_prompt=Path(args.system_prompt_file).read_text(), model=args.model or c.model.model,
            run_dir=Path(args.run_dir), role=args.profile, access=c.model.claude_code_access,
            timeout=float(args.timeout)))
    except (ProviderNotAllowed, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if result.timed_out:
        print(f"run stopped at the time limit; output in {result.output_path}", file=sys.stderr)
        return 124
    print(f"run finished (exit {result.exit_code}); output in {result.output_path}")
    if result.final:
        print(f"result: {str(result.final.get('result', ''))[:500]}")
    return 0 if result.exit_code == 0 else 1


def cmd_ask(args) -> int:
    container = _container(args)
    c = container.config()
    model = container.model(c.model, env=dict(os.environ))
    request = ModelRequest(
        system=args.system or "",
        messages=(Message("user", args.prompt),),
        max_tokens=args.max_tokens,
    )
    resp = model.complete(request)
    container.record_model_call(args.agent, resp, ticket=args.ticket, provider=model.name)
    print(resp.text)
    print(f"\n[{model.name} {resp.model}: {resp.input_tokens} in, {resp.output_tokens} out, "
          f"{resp.cache_read_tokens} cache-read, {resp.duration_ms} ms]", file=sys.stderr)
    return 0


def _offer_claude_code_access(container, *, interactive: bool) -> None:
    """Say where Claude Code access stands and, where a person may turn it on, offer to (issue 130). The offer defaults to
    yes: they are allowed, Claude Code is installed and signed in, and the one thing left is a switch. Where it is disallowed
    the operator is named with a request to send, and nothing is offered. A person who is not at a terminal is told the
    command, spelled so it runs as written."""
    service = container.claude_access()
    state = service.state()
    if state == claude_access.ENABLED:
        return
    w = claude_access.words(state)
    print(f"\n{w.headline}. {w.detail}")
    if state == claude_access.DISALLOWED:
        print(f"{w.fix}\n\n{claude_access.request_text()}")
        return
    if state != claude_access.OFF:
        print(w.fix + (f" Run `{w.command}`." if w.command else ""))
        return
    print(CLAUDE_CODE_ACCESS_ALLOWS)
    if interactive and _ask("Turn it on now? (y/n)", "y").lower() in ("y", "yes"):
        service.enable()
        print("Claude Code access is on.")
        return
    print("Turn it on later in Settings (the Claude Code access box), or run `pokepod model set --enable-claude-code`.")


def _on_path() -> tuple[bool, str]:
    """Whether a bare `pokepod` resolves in a new shell, and the fix when it does not (issue 130)."""
    import shutil
    found = shutil.which("pokepod")
    if found:
        return True, found
    folder = os.path.dirname(sys.executable)  # the bin folder of the Python that runs this: where this install's script is
    link = f"mkdir -p ~/.local/bin && ln -sf {shlex.quote(os.path.join(folder, 'pokepod'))} ~/.local/bin/pokepod"
    return False, ("a new terminal will not find the command pokepod. Install it where PATH reaches (`pipx install .` or "
                   f"`uv tool install .`), or link it: `{link}` and add ~/.local/bin to PATH. Until then every command Pokepod "
                   "shows is spelled with the full path, so it still runs.")


def _port_busy(host: str, port: int) -> str:
    """A sentence when something already listens on host:port, else "". Checked before the address is printed, so the
    line "Pokepod is at ..." is never shown for a server that did not start."""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError as e:
            return f"port {port} on {host} cannot be used ({e.strerror or e})."
    return ""


def cmd_serve(args) -> int:
    """One boot command: upgrade the database if needed, turn Claude Code access on by default, then serve the app."""
    import webbrowser
    import uvicorn
    from pokepod.entrypoints.web.app import create_app
    path = _db_path(args)
    cfg = _cfg_path(args)
    os.environ["POKEPOD_DB"] = str(path)
    if getattr(args, "config", None):
        os.environ["POKEPOD_CONFIG"] = str(cfg)
    cmd_upgrade(argparse.Namespace(db=str(path), config=getattr(args, "config", None), dry_run=False))
    try:
        _container(args).claude_access().apply_default()
    except Exception:
        pass
    if (busy := _port_busy(args.host, args.port)):
        print(f"error: {busy} Choose another port, for example `pokepod serve --port {args.port + 1}`, or stop what is using "
              f"it (`lsof -iTCP:{args.port} -sTCP:LISTEN`).", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Pokepod is at {url}  (Ctrl-C stops it)")
    if args.open:
        webbrowser.open(url)
    uvicorn.run(create_app, factory=True, host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_doctor(args) -> int:
    container = _container(args)
    container.claude_access().apply_default()  # a new install that can run Claude Code turns it on (issue 130)
    report = container.doctor_report()
    checks = report["checks"]
    print(container.machine_checks.format_checks(checks))
    facts = container.version_facts()
    if facts["stale"]:  # the checkout moved (a pull, a checkout of a tag) and the install did not follow
        print(f"NOTE   pokepod {facts['installed']} is installed, but the code on disk says {facts['source']}: reinstall it "
              f"(`pokepod update --to v{facts['source']}` does the install step again), then restart.")
    else:
        print(f"ok     pokepod version: {facts['installed']}")
    on_path, path_note = _on_path()
    print(f"ok     pokepod is on your PATH: {path_note}" if on_path else f"NOTE   pokepod is not on your PATH: {path_note}")
    for line in report["lines"]:
        print(line)
    failed = [ch for ch in checks if ch.failed]
    if any(ch.name == "claude code access" for ch in failed):
        _offer_claude_code_access(container, interactive=sys.stdin.isatty())
        failed = [ch for ch in failed if ch.name != "claude code access" or not container.config().model.claude_code_access]
    count = len(failed) + report["extra"]
    if getattr(args, "fix", False) and report["failures"]:
        _fix_failures(container, report["failures"], ask=input if sys.stdin.isatty() else None)
        report = container.doctor_report()
        failed = [ch for ch in report["checks"] if ch.failed]
        count = len(failed) + report["extra"]
    if count:
        print(f"\n{count} check(s) failed.", file=sys.stderr)
        return 1
    print("\nall required checks passed.")
    return 0


def _fix_failures(container, failures, *, ask) -> None:
    """`pokepod doctor --fix`: for each failure, say what Pokepod found and thinks, show the exact command, and run it only when
    the person says yes. The same service the wizard uses, so the two cannot differ."""
    from pokepod.domain.workspace import resolution as res
    service = container.resolution()
    if ask is None:
        print("\n--fix asks before each action, so it needs a terminal. Nothing was changed.")
        return
    print("\nFixing: nothing runs until you say yes.")
    for failure in failures:
        proposal = service.proposal(failure)
        while True:
            d, a = proposal.diagnosis, proposal.action
            print(f"\n{failure.check}: {d.summary}")
            print(f"  Likely cause: {d.cause} ({d.says})")
            print(f"  Why: {d.why}")
            if proposal.tried:
                print("  Already tried: " + "; ".join(f"{t.label} ({t.outcome})" for t in proposal.tried))
            if a.runnable:
                print(f"  Fix: {a.label}\n    command: {a.command}\n    touches: {a.touches}")
                if a.kind == res.START:
                    print("    then: " + " ".join(a.steps))
                choice = ask("  Run this fix? [y]es / [n]o, skip / [s]uggest another way: ").strip().lower()
            else:
                print(f"  {a.label} ({a.who or 'you'}):")
                for step in a.steps:
                    print(f"    - {step}")
                if a.kind == res.OPERATOR:
                    print(f"  Message to send:\n    {a.request}")
                choice = ask("  Done, check again? [c]heck / [n]o, skip / [s]uggest another way: ").strip().lower()
            if choice in ("s", "suggest"):
                proposal = service.suggest(failure, ask("  What should Pokepod try instead? ").strip() or "(nothing)")
                continue
            if choice in ("y", "yes", "c", "check"):
                try:
                    out = service.run(failure) if a.runnable else service.check_again(failure)
                    if out.get("needs_confirm"):
                        if ask(f"  This needs its own confirm: {out['needs_confirm']} Type 'yes' to run it: ").strip() != "yes":
                            break
                        out = service.run(failure, confirmed=True)
                except Exception as e:
                    print(f"  {e}")
                    break
                print(f"  {out['message']}")
                if out.get("output"):
                    print("  output: " + str(out["output"]).replace("\n", "\n          ")[:1500])
                if out.get("ok") and not out.get("waiting"):
                    break
                if out.get("waiting"):
                    ask("  Press Enter when you have done your part. ")
                    out = service.check_again(failure)
                    print(f"  {out['message']}")
                    if out["ok"]:
                        break
                proposal = out.get("proposal") or service.proposal(failure)
                continue
            break


def build_parser(plugin_commands: dict | None = None) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pokepod", description="Agentic workflow shell")
    p.add_argument("--config", help="path to workflow.json (default: $POKEPOD_CONFIG or ./workflow.json)")
    p.add_argument("--version", action="version", version=f"pokepod {core_version()}")
    sub = p.add_subparsers(dest="cmd", required=True)

    link = sub.add_parser("link", help="link a repo or board")
    lsub = link.add_subparsers(dest="what", required=True)
    lr = lsub.add_parser("repo", help="link an internal repo (a local git repository)")
    lr.add_argument("name", help="lowercase name, e.g. api")
    lr.add_argument("repo_path", metavar="PATH", help="path to the local git repository")
    lr.set_defaults(func=cmd_link_repo)
    lb = lsub.add_parser("board", help="link a Jira board")
    lb.add_argument("provider", choices=BOARD_PROVIDERS)
    lb.add_argument("ref", help="numeric Jira board id")
    lb.add_argument("--label", help="a name to show in `pokepod list`")
    lb.set_defaults(func=cmd_link_board)

    un = sub.add_parser("unlink", help="remove a linked repo or board")
    un.add_argument("kind", choices=["repo", *BOARD_PROVIDERS])
    un.add_argument("ref")
    un.set_defaults(func=cmd_unlink)

    ls = sub.add_parser("list", help="show linked repos and boards")
    ls.set_defaults(func=cmd_list)

    ck = sub.add_parser("check", help="verify every link resolves with current credentials")
    ck.set_defaults(func=cmd_check)

    run = sub.add_parser("run", help="start a workflow run (shell stages only)")
    run.add_argument("request")
    run.add_argument("--thread", required=True, help="run id, reused by `pokepod resume`")
    run.add_argument("--db", default="runs.sqlite")
    run.set_defaults(func=cmd_run)

    us = sub.add_parser("usage", help="audit token use per agent from the local ledger")
    us.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    us.add_argument("--backfill", action="store_true", help="first record tokens for past runs, from their logs")
    us.set_defaults(func=cmd_usage)

    ap = sub.add_parser("app", help="find and prove the command that starts your app, so QA can open it in a browser")
    ap.add_argument("app_cmd", choices=["find", "check", "skip", "signin", "leftovers"],
                    help="find: pick a command and try it. check: start the saved one again. skip: no browser checks. "
                         "signin: sign in once in a browser, for apps QA cannot sign in to (single sign-on, a second factor). "
                         "leftovers: stop apps an earlier run started and left running")
    ap.add_argument("name", nargs="?", default=None, help="signin: the app")
    ap.add_argument("--url", default="", help="signin: the address of the running app (default: start it)")
    ap.add_argument("--forget", action="store_true", help="signin: remove the saved session")
    ap.set_defaults(func=cmd_app)

    sc = sub.add_parser("scout", help="the environment scout: work out how each app is run, and write the note agents start from")
    sc.add_argument("scout_cmd", choices=["run", "list"], help="run: look at the apps now. list: what it found")
    sc.add_argument("app", nargs="?", default=None, help="one app (default: each)")
    sc.add_argument("--trigger", default="manual", choices=["manual", "attach", "failed", "upgrade", "stale"])
    sc.set_defaults(func=cmd_scout)

    ev = sub.add_parser("eval", help="your own eval cases and runs of the agents on them")
    esub = ev.add_subparsers(dest="what", required=True)

    def common(sp):
        sp.add_argument("--repo", default=None, help="which linked repo (needed when several are linked)")
        sp.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")

    ea = esub.add_parser("add", help="add a case: a task, the commit to start from, and how to check it")
    common(ea)
    ea.add_argument("--title")
    ea.add_argument("--brief", help="the task text")
    ea.add_argument("--brief-file", help="the task text, from a file")
    ea.add_argument("--start", help="the commit the agent starts from")
    ea.add_argument("--test-cmd", dest="test_cmd", default=None, help="passes when the work is right; without it a judge decides")
    ea.add_argument("--nature", default="other", help="kind of work, for your own sorting and for sharing")
    ea.add_argument("--from-issue-file", help="a case file written by evals/harvest_issues.py verify")
    ea.add_argument("--python", default=sys.executable, help="the Python that runs an issue case's tests")
    ea.set_defaults(func=cmd_eval_add)
    el = esub.add_parser("list", help="the cases and how many runs each has")
    common(el)
    el.set_defaults(func=cmd_eval_list)
    er = esub.add_parser("run", help="run dev on cases, as a named variant; asks first, shows the expected cost")
    common(er)
    er.add_argument("--variant", required=True, help="a name for this setup, e.g. base or terse-prompt")
    er.add_argument("--case", type=int, action="append", help="a case id (repeat for several; default all)")
    er.add_argument("--repeat", type=int, default=3, help="runs per case: one run says little (default 3)")
    er.add_argument("--model", default=None)
    er.add_argument("--dev-prompt-file", help="try this text as dev's prompt instead of the current one")
    er.add_argument("--timeout", type=float, default=1800)
    er.add_argument("--yes", action="store_true", help="do not ask first")
    er.set_defaults(func=cmd_eval_run)
    es = esub.add_parser("results", help="variants side by side: pass rate and tokens per run")
    common(es)
    es.add_argument("--against", nargs=2, metavar=("A", "B"), help="also list the cases two variants both ran")
    es.set_defaults(func=cmd_eval_results)

    esh = esub.add_parser("share", help="show exactly what would be sent, and share the results if you say yes")
    common(esh)
    esh.add_argument("--yes", action="store_true", help="do not ask first")
    esh.set_defaults(func=cmd_eval_share)

    pr = esub.add_parser("paired", help="one task down two paths, the Pokepod harness and plain Claude Code, compared")
    psub = pr.add_subparsers(dest="paired_cmd", required=True)
    pru = psub.add_parser("run", help="work a ticket (or typed task) both ways; asks first, costs about double")
    common(pru)
    pru.add_argument("--ticket", help="a ticket key on the board")
    pru.add_argument("--case", type=int, help="one of your eval cases (its task, starting commit and test)")
    pru.add_argument("--title")
    pru.add_argument("--brief")
    pru.add_argument("--brief-file")
    pru.add_argument("--start", help="the commit or branch both paths start from (default: the base branch)")
    pru.add_argument("--test-cmd", dest="test_cmd", default=None)
    pru.add_argument("--nature", default="other")
    pru.add_argument("--app", default="")
    pru.add_argument("--model", default=None)
    pru.add_argument("--timeout", type=float, default=1800, help="seconds each agent may take")
    pru.add_argument("--token-cap", type=int, default=0, help="stop starting agents on a path past this many tokens (0: none)")
    pru.add_argument("--one-at-a-time", action="store_true", help="run the paths one after the other instead of side by side")
    pru.add_argument("--yes", action="store_true", help="do not ask first")
    pru.set_defaults(func=cmd_paired_run)
    prl = psub.add_parser("list", help="the paired runs and the totals")
    common(prl)
    prl.set_defaults(func=cmd_paired_list)
    prs = psub.add_parser("show", help="one paired run, blind until you give a verdict")
    common(prs)
    prs.add_argument("id", type=int)
    prs.add_argument("--patch", action="store_true", help="print each change in full")
    prs.set_defaults(func=cmd_paired_show)
    prv = psub.add_parser("verdict", help="your blind verdict: A, B or equal")
    common(prv)
    prv.add_argument("id", type=int)
    prv.add_argument("choice", help="A, B or equal")
    prv.add_argument("--score-a", type=int, default=None, help="optional, 1 to 5")
    prv.add_argument("--score-b", type=int, default=None, help="optional, 1 to 5")
    prv.add_argument("--reason", default="")
    prv.set_defaults(func=cmd_paired_verdict)
    pre = psub.add_parser("export", help="everything as JSON, for your own analysis")
    common(pre)
    pre.set_defaults(func=cmd_paired_export)
    pra = psub.add_parser("adopt", help="apply one result to a ticket's checkout and carry on from there; keeps the other")
    common(pra)
    pra.add_argument("id", type=int)
    pra.add_argument("arm", choices=["harness", "naked"])
    pra.add_argument("ticket", help="the ticket key whose checkout gets the change")
    pra.set_defaults(func=cmd_paired_adopt)

    oc = sub.add_parser("outcomes", help="what became of the lines Dev wrote: still there, rewritten, fixed (reads git; local)")
    oc.add_argument("outcomes_cmd", choices=["check", "show"], help="check: look at git for the windows that are due. show: the numbers")
    oc.add_argument("--repo", default=None, help="which linked repo (needed when several are linked)")
    oc.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    oc.set_defaults(func=cmd_outcomes)

    rt = sub.add_parser("route", help="show which agent owns a ticket status")
    rt.add_argument("status")
    rt.add_argument("--hotfix", action="store_true", help="treat the ticket as carrying the hotfix label")
    rt.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    rt.set_defaults(func=cmd_route)

    sy = sub.add_parser("sync", help="apply a sync payload from the Claude session (see docs/sync-format.md)")
    sy.add_argument("from_file", metavar="FILE", help="JSON payload")
    sy.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    sy.set_defaults(func=cmd_sync)

    bd = sub.add_parser("board", help="show the active sprint, grouped by stage")
    bd.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    bd.set_defaults(func=cmd_board)

    bl = sub.add_parser("backlog", help="show the backlog (tickets in no sprint), grouped by stage")
    bl.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    bl.set_defaults(func=cmd_backlog)

    up = sub.add_parser("upgrade", help="back up the database, then apply pending schema steps")
    up.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    up.add_argument("--dry-run", action="store_true", help="list the steps that would run; change nothing")
    up.set_defaults(func=cmd_upgrade)
    upd = sub.add_parser("update", help="see whether a newer Pokepod is out, and move this install to it (asks first; backs up first)")
    upd.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    upd.add_argument("--check", action="store_true", help="only say whether a newer version is out (one request to GitHub's public release list; nothing is installed)")
    upd.add_argument("--json", action="store_true", help="with --check: the answer as JSON")
    upd.add_argument("--pre", action="store_true", help="count pre-releases (alpha, beta) even when a stable release exists")
    upd.add_argument("--to", metavar="TAG", default=None, help="go to this release (a tag like v0.1.0a1), also to move back to an older one")
    upd.add_argument("--yes", action="store_true", help="do it without being asked to type the word (for scripts)")
    upd.add_argument("--dry-run", action="store_true", help="show the steps and change nothing")
    upd.add_argument("--force", action="store_true", help="go ahead although the checkout has changes that are not committed")
    upd.set_defaults(func=cmd_update)
    ri = sub.add_parser("reinstall", help="a fresh install and a fresh setup: shows what it would remove, backs up, removes it, starts over")
    ri.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB, or $POKEPOD_HOME/pokepod.sqlite, or ./pokepod.sqlite)")
    ri.add_argument("--yes", action="store_true", help="do it without being asked to type the word (for scripts)")
    ri.add_argument("--dry-run", action="store_true", help="only show what would be removed and kept")
    ri.add_argument("--no-backup", dest="no_backup", action="store_true", help="skip the backup (fast, for a throwaway install)")
    ri.add_argument("--keep-settings", dest="keep_settings", action="store_true", help="keep the config file")
    ri.add_argument("--keep-sessions", dest="keep_sessions", action="store_true", help="keep saved browser sign-ins")
    ri.add_argument("--keep-memory", dest="keep_memory", action="store_true", help="keep fix memory, app notes and outcomes")
    ri.add_argument("--worktrees", action="store_true", help="also remove the ticket checkouts Pokepod made (refused when one has unsaved work)")
    ri.add_argument("--force", action="store_true", help="with --worktrees: remove checkouts that have unsaved work")
    ri.add_argument("--restore", metavar="BACKUP", default=None, help="put a backup made by this command back")
    ri.add_argument("--scratch", metavar="DIR", default=None,
                    help="make an empty throwaway install in DIR to run the setup wizard on, without touching this one "
                         "(use it with POKEPOD_HOME=DIR). Reinstall it again with POKEPOD_HOME=DIR pokepod reinstall --yes --no-backup")
    ri.set_defaults(func=cmd_reinstall)
    ini = sub.add_parser("init", help="set up this machine: connect the MCP, then pick the repos you work on")
    ini.add_argument("--mcp-connected", action="store_true", help="say the Atlassian MCP is already connected")
    ini.add_argument("--enable-claude-code", action="store_true",
                     help="turn on Claude Code access (without this, init asks, and the answer is no unless you say yes)")
    ini.add_argument("--root", action="append", default=[], metavar="FOLDER",
                     help="folder to look in for git repos (repeat for more)")
    ini.add_argument("--pick", default=None, metavar="N,N,...", help="numbers of the repos to link")
    ini.add_argument("--forge", default=None, help="the source control for each repo linked (no default)")
    ini.add_argument("--host", default=None, help="the GitLab host, when --forge is gitlab")
    ini.set_defaults(func=cmd_init)

    ob = sub.add_parser("outbox", help="moves waiting to be pushed to Jira (used by the Jira agent)")
    ob_sub = ob.add_subparsers(dest="outbox_cmd", required=True)
    ob_list = ob_sub.add_parser("list", help="every outbox item, as JSON")
    ob_list.add_argument("--status", default=None)
    ob_pending = ob_sub.add_parser("pending", help="items waiting to be planned, as JSON")
    ob_plan = ob_sub.add_parser("plan", help="decide what to send, given the observed Jira state (JSON)")
    ob_plan.add_argument("from_file", metavar="FILE")
    ob_ack = ob_sub.add_parser("ack", help="record the results of the sends (JSON)")
    ob_ack.add_argument("from_file", metavar="FILE")
    ob_retry = ob_sub.add_parser("retry", help="put a blocked, conflicted, failed, or stuck item back to pending")
    ob_retry.add_argument("id", type=int)
    for outbox_parser in (ob_list, ob_pending, ob_plan, ob_ack, ob_retry):
        outbox_parser.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    ob.set_defaults(func=cmd_outbox)

    st = sub.add_parser("status", help="when the board last synced, what is in scope, and what is blocked")
    st.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    st.set_defaults(func=cmd_status)

    wfp = sub.add_parser("workflow", help="print the workflow the code defines: stages, who runs each, and the moves")
    wfp.add_argument("--text", action="store_true", help="plain text instead of JSON")
    wfp.set_defaults(func=cmd_workflow)

    ag = sub.add_parser("agents", help="run the agents: tick over the board, or dispatch a pull request")
    ag_sub = ag.add_subparsers(dest="agents_cmd", required=True)
    at = ag_sub.add_parser("tick", help="run the role for each ticket that needs one (dry run unless --apply)")
    at.add_argument("--apply", action="store_true")
    at.add_argument("--repo", default=None, help="linked internal repo name")
    at.add_argument("--runs", default=None, help="directory for worktrees and run output (default: config)")
    at.add_argument("--test-cmd", default=None, help="shell command that runs the project's tests (default: config)")
    at.add_argument("--model", default=None)
    at.add_argument("--db", default=None)
    at.add_argument("--config", default=None)
    at.set_defaults(func=cmd_agents_tick)
    ap = ag_sub.add_parser("publish", help="dispatch: push the ticket's branch and open a real pull request (needs --confirm)")
    ap.add_argument("key")
    ap.add_argument("--repo", default=None)
    ap.add_argument("--confirm", action="store_true")
    ap.add_argument("--db", default=None)
    ap.add_argument("--config", default=None)
    ap.set_defaults(func=cmd_agents_publish)

    bt = sub.add_parser("bots", help="bot accounts: set them up, or see what they may do")
    bt_sub = bt.add_subparsers(dest="bots_cmd", required=True)
    bs = bt_sub.add_parser("setup", help="ask whether to create bot credentials, then create them")
    bs.add_argument("--domain", default=None, help="accounts are <role>@<domain> (default: example.com)")
    bs.add_argument("--yes", action="store_true", help="skip the question and create them")
    bs.add_argument("--config", default=None)
    bs.set_defaults(func=cmd_bots_setup)
    bp = bt_sub.add_parser("permissions", help="show what the bots may and may not do")
    bp.set_defaults(func=cmd_bots_permissions)

    ev = sub.add_parser("env", help="local environment: start or stop a project's app for the bots and you")
    ev.add_argument("env_cmd", choices=["up", "down", "status"])
    ev.add_argument("--repo", default=None, help="linked repo to run (up)")
    ev.add_argument("--name", default=None, help="environment name (default: app)")
    ev.add_argument("--config", default=None)
    ev.set_defaults(func=cmd_env)

    pk = sub.add_parser("pickup", help="dev pickup: move ready tickets to in_dev (dry run unless --apply)")
    pk.add_argument("--apply", action="store_true", help="actually move the tickets")
    pk.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    pk.set_defaults(func=cmd_pickup)

    mv = sub.add_parser("move", help="move a ticket to an internal stage (the harness or an agent role)")
    mv.add_argument("key")
    mv.add_argument("stage")
    mv.add_argument("--actor", required=True, help="who is moving it, e.g. dev, qa, user")
    mv.add_argument("--reason", required=True)
    mv.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    mv.set_defaults(func=cmd_move)

    fl = sub.add_parser("flag", help="flag a ticket for a human, or clear a flag (user only)")
    fl.add_argument("key")
    fl.add_argument("flag", choices=["needs-human", "blocked"])
    fl.add_argument("--actor", required=True)
    fl.add_argument("--reason", default=None)
    fl.add_argument("--clear", action="store_true", help="clear the flag instead of setting it")
    fl.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    fl.set_defaults(func=cmd_flag)

    sp = sub.add_parser("sprints", help="list sprints")
    sp.add_argument("--state", choices=["future", "active", "closed"], default=None)
    sp.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    sp.set_defaults(func=cmd_sprints)

    kl = sub.add_parser("kill", help="kill switch: stop all agent dispatch")
    kl.add_argument("state", choices=["on", "off", "status"])
    kl.add_argument("--db", default=None)
    kl.set_defaults(func=cmd_kill)

    pl = sub.add_parser("poll", help="hourly fallback: pull recent Jira changes and route them")
    pl.add_argument("--db", default=None)
    pl.set_defaults(func=cmd_poll)

    res = sub.add_parser("resume", help="answer the approval gate for a run")
    res.add_argument("thread")
    res.add_argument("--db", default="runs.sqlite")
    g = res.add_mutually_exclusive_group(required=True)
    g.add_argument("--approve", action="store_true")
    g.add_argument("--reject", dest="approve", action="store_false")
    res.set_defaults(func=cmd_resume)

    md = sub.add_parser("model", help="show or set the model engine")
    msub = md.add_subparsers(dest="model_cmd", required=True)
    ms = msub.add_parser("status", help="show provider, model, and whether credentials are set")
    ms.set_defaults(func=cmd_model_status)
    mset = msub.add_parser("set", help="change the provider or model in workflow.json")
    mset.add_argument("--provider", help="ollama, anthropic-api, or claude-code")
    mset.add_argument("--model")
    mset.add_argument("--base-url", dest="base_url")
    mset.add_argument("--api-key-env", dest="api_key_env", help="env var that holds the key")
    access = mset.add_mutually_exclusive_group()
    access.add_argument("--enable-claude-code", dest="claude_code_access", action="store_const", const=True,
                        help="allow Claude Code runs on this machine (on by itself on a new install; refused where the operator forbids it)")
    access.add_argument("--disable-claude-code", dest="claude_code_access", action="store_const", const=False)
    mset.set_defaults(func=cmd_model_set)

    cf = sub.add_parser("config", help="set how many agent runs may be in flight at once")
    csub = cf.add_subparsers(dest="config_cmd", required=True)
    cs = csub.add_parser("set", help=f"set one value in workflow.json: {', '.join(CONFIG_KEYS)}")
    cs.add_argument("key")
    cs.add_argument("value")
    cs.set_defaults(func=cmd_config_set)

    rc = sub.add_parser("run-claude", help="start one Claude Code run in a ticket's worktree")
    rc.add_argument("--worktree", required=True, help="the ticket's git worktree")
    rc.add_argument("--prompt-file", dest="prompt_file", required=True, help="ticket text for this run")
    rc.add_argument("--system-prompt-file", dest="system_prompt_file", required=True,
                    help="the agent's prompt, e.g. prompts/dev.md")
    rc.add_argument("--run-dir", dest="run_dir", required=True, help="where this run's files are kept")
    rc.add_argument("--profile", default="dev", help="what the run may do (see pokepod.claude_run.PROFILES)")
    rc.add_argument("--gateway-cmd", dest="gateway_cmd", required=True,
                    help="command that starts the tool gateway's MCP server")
    rc.add_argument("--model", help="model name (default: the configured model)")
    rc.add_argument("--timeout", default="3600", help="seconds before the run is stopped")
    rc.set_defaults(func=cmd_run_claude)

    ask = sub.add_parser("ask", help="send one prompt through the configured model engine")
    ask.add_argument("prompt")
    ask.add_argument("--agent", default="manual", help="agent name recorded in the ledger")
    ask.add_argument("--ticket", help="ticket key recorded in the ledger")
    ask.add_argument("--system", help="system prompt")
    ask.add_argument("--max-tokens", dest="max_tokens", type=int, default=1024)
    ask.add_argument("--db", default=None, help="ledger file (default: $POKEPOD_DB or ./pokepod.sqlite)")
    ask.set_defaults(func=cmd_ask)

    sv = sub.add_parser("serve", help="start Pokepod on this machine: upgrades the database, then serves the app")
    sv.add_argument("--db", default=None, help="SQLite file (default: $POKEPOD_DB, or $POKEPOD_HOME/pokepod.sqlite, or ./pokepod.sqlite)")
    sv.add_argument("--port", type=int, default=8000)
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--open", action="store_true", help="open the app in your browser")
    sv.set_defaults(func=cmd_serve)
    doc = sub.add_parser("doctor", help="check that this Mac is ready to run the Claude Code flow")
    doc.add_argument("--fix", action="store_true",
                     help="for each failure, show what Pokepod found and the exact fix, and run it only when you say yes")
    doc.set_defaults(func=cmd_doctor)
    lk = sub.add_parser("lock", help="write pokepod.lock: the core and plugin versions this config loads")
    lk.set_defaults(func=cmd_lock)
    pl = sub.add_parser("plugins", help="see the plugins: loaded, refused, disabled, or not installed")
    pl_sub = pl.add_subparsers(dest="plugins_cmd", required=True)
    pl_sub.add_parser("list", help="list the plugins and their status").set_defaults(func=cmd_plugins_list)
    pe = pl_sub.add_parser("enable", help="turn on installed plugins in the config")
    pe.add_argument("names", nargs="*", help="plugin names, e.g. rAlexander89/jira")
    pe.add_argument("--all", action="store_true", help="every installed plugin")
    pe.set_defaults(func=cmd_plugins_enable)
    for name, (plugin, add_parser, run) in (plugin_commands or {}).items():
        if name in sub.choices:
            raise ConfigError(f"plugin {plugin} cannot add the command {name!r}: pokepod already has it")
        bp = sub.add_parser(name, help=f"added by the {plugin} plugin")
        add_parser(bp)
        bp.set_defaults(func=lambda args, run=run: run(args))
    return p


def _reinstall_world(args):
    """(db, config, runs folder, started folder, repo paths, a note when the config could not be read). Reads the config
    on its own: a reinstall has to work on an install whose database or config is broken."""
    db, cfg_path = _db_path(args), _cfg_path(args)
    note = ""
    try:
        cfg = workspace_config.load(cfg_path)
        runs, repos = Path(os.path.expanduser(cfg.agents.runs_dir)), tuple(r.path for r in cfg.repos)
    except ConfigError as e:
        runs, repos, note = Path(os.path.expanduser(Config().agents.runs_dir)), (), f"the config could not be read ({e})"
    return db, cfg_path, runs, started_apps.folder(), repos, note


def _migrator(cfg_path: Path):
    def migrate(db: Path) -> None:
        upgrade(db, extra=plugin_namespaces(load_for_config(workspace_config.load(cfg_path))))
    return migrate


def cmd_reinstall(args) -> int:
    """`pokepod reinstall`: the dry run, the backup, the removal, a fresh database; or `--restore`, or `--scratch`."""
    disk = reinstall_disk
    from pokepod.domain.workspace import reinstall as rules
    db, cfg_path, runs, started, repos, note = _reinstall_world(args)
    migrate = _migrator(cfg_path)
    if args.scratch:
        try:
            folder = disk.scratch(Path(args.scratch), lambda d: upgrade(d, extra=plugin_namespaces(load_for_config(
                workspace_config.load(d.with_name("workflow.json"))))))
        except FileExistsError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        print(f"A throwaway install is ready at {folder}. Your real install is not touched.")
        print(f"  POKEPOD_HOME={folder} pokepod init")
        print(f"  POKEPOD_HOME={folder} python -m uvicorn --factory pokepod.entrypoints.web.app:create_app --port 8001")
        print(f"Start the wizard over: POKEPOD_HOME={folder} pokepod reinstall --yes --no-backup")
        print(f"Remove it: rm -rf {folder}")
        return 0
    found = disk.find(db=db, config=cfg_path, runs_dir=runs, started_dir=started, repos=repos)
    if args.restore:
        if found.running:
            print("error: " + "; ".join(found.running), file=sys.stderr)
            return 2
        if not (args.yes or _confirmed(f"Put the backup {args.restore} back over this install", rules.CONFIRM_WORD)):
            print("Nothing changed. Add --yes to restore.")
            return 0 if not args.yes and not sys.stdin.isatty() else 1
        if not args.no_backup and (db.exists() or cfg_path.exists()):
            print(f"backup of what is here now: {disk.backup(db=db, config=cfg_path)}")
        try:
            done = disk.restore(Path(args.restore), db=db, config=cfg_path)
        except disk.RestoreError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        migrate(db)
        print("restored: " + ", ".join(done))
        return 0
    keep = frozenset(k for k in ("settings", "sessions", "memory") if getattr(args, f"keep_{k}"))
    plan = rules.build(found, keep=keep, worktrees=args.worktrees, force=args.force)
    if note:
        print(f"Note: {note}. Only files Pokepod names itself are removed.")
        if args.worktrees:
            print("error: --worktrees needs a readable config, so your repositories can be left alone", file=sys.stderr)
            return 2
    for line in rules.lines(plan, backup=not args.no_backup):
        print(line)
    if not plan.ok:
        return 2
    if args.dry_run:
        print("Dry run: nothing was changed.")
        return 0
    if not (plan.remove or plan.keep_memory):
        return 0
    if not args.yes and not _confirmed("This removes what is listed above", rules.CONFIRM_WORD):
        print("Nothing was changed. Add --yes to go ahead without being asked." if not sys.stdin.isatty() else "Nothing was changed.")
        return 0 if not sys.stdin.isatty() else 1
    roots = (db.parent, cfg_path.parent, runs, started)
    try:
        report = disk.execute(plan, found, db=db, config=cfg_path, roots=roots, migrate=migrate, started_dir=started,
                              make_backup=not args.no_backup)
    except (OSError, RuntimeError, sqlite3.Error) as e:
        print(f"error: nothing further was removed: {e}", file=sys.stderr)
        return 2
    if report.backup:
        print(f"backup: {report.backup}  (put it back with `pokepod reinstall --restore {report.backup}`)")
    if report.orphans_stopped:
        print(f"stopped {report.orphans_stopped} app(s) a killed run had left")
    print(f"removed {len(report.removed)} item(s). The database is new and current." + (f" {report.memory_rows} memory row(s) kept." if plan.keep_memory else ""))
    for e in report.errors:
        print(f"could not remove: {e}", file=sys.stderr)
    print("Next: run `pokepod init`, or open the app: it starts at step one of setup.")
    return 1 if report.errors else 0


def _confirmed(question: str, word: str) -> bool:
    """Ask on a terminal: the word has to be typed. Off a terminal the answer is no, so a script must say --yes."""
    if not sys.stdin.isatty():
        return False
    try:
        return input(f"{question}. Type `{word}` to go ahead: ").strip().lower() == word
    except EOFError:
        return False


def cmd_upgrade(args) -> int:
    path = _db_path(args)
    extra = plugin_namespaces(load_for_config(workspace_config.load(_cfg_path(args))))
    report = upgrade(path, dry_run=args.dry_run, extra=extra)
    cfg_path = _cfg_path(args)
    if args.dry_run:
        if cfg_path.exists():
            print(f"config {cfg_path}: format {workspace_config.load(cfg_path).schema_version} "
                  f"(the current format is {CONFIG_FORMAT_VERSION})")
    else:
        cu = upgrade_config(cfg_path)
        if cu.backup:
            print(f"config {cfg_path}: format {cu.from_version} -> {cu.to_version}; backup: {cu.backup}")
    if not report.steps:
        print(f"{path}: up to date")
        if not args.dry_run:
            _announce_apps(args)
        return 0
    for namespace, version, name in report.steps:
        print(f"  {namespace} {version}: {name}")
    if args.dry_run:
        print(f"dry run: {len(report.steps)} step(s) would run. Nothing changed.")
    else:
        if report.backup:
            print(f"backup: {report.backup}")
        print(f"{len(report.steps)} step(s) applied to {path}")
        _announce_apps(args)
    return 0


def _announce_apps(args) -> None:
    """After an upgrade: an install with several apps and none set up is told once, in Needs you and here."""
    try:
        container = _container(args)
        if container.announce_apps_setup():
            print("Apps: this repo holds several apps and none is set up. See Needs you, or open /settings/apps#set-up.")
        elif container.apps_unset():
            print("Apps: not set up. QA does not open an app until you set up at least one (/settings/apps#set-up).")
        if container.announce_app_review():
            print("Apps: the repo's own instructions name a different command than a saved one. See Needs you, or open /settings/apps#review.")
    except Exception:
        pass  # an upgrade never fails over a notice


def cmd_update(args) -> int:
    """`pokepod update --check`: is a newer version out. `pokepod update`: show the steps, ask, then do them."""
    import json as _json
    from pokepod.domain.workspace import release as rel_rules
    from pokepod.domain.workspace import update_plan as plans
    container = _container(args)
    say = lambda text="": print(container.shown(text))  # noqa: E731  commands in the text run as written from any shell
    svc = container.updates()
    if args.check:
        found = svc.check(pre=args.pre)
        if args.json:
            print(_json.dumps({"current": found.current, "verdict": found.verdict, "error": found.error,
                               "latest": found.latest.tag if found.latest else "",
                               "prerelease": bool(found.latest and found.latest.prerelease),
                               "url": found.latest.url if found.latest else ""}))
            return 2 if found.error else 0
        if found.error:
            print(f"Could not check for updates: {found.error}", file=sys.stderr)
            return 2
        if found.latest is None:
            say(f"No release has been published yet. You have {found.current}.")
        elif found.newer:
            say(f"Pokepod {found.latest.version} is available (you have {found.current}).")
            if found.latest.url:
                say(f"  {found.latest.url}")
            notes = rel_rules.summary([rel_rules.Section(found.latest.version, found.latest.tag, found.latest.published, found.latest.notes)])
            for line in notes.splitlines():
                print(f"  - {line}")  # release notes are prose, printed as written
            say("Nothing was installed. Run `pokepod update` to see the steps first.")
        elif found.verdict == "unknown":
            say(f"You run an unreleased build ({found.current}). The newest release is {found.latest.version}.")
        else:
            say(f"Pokepod {found.current} is up to date (the newest release is {found.latest.version}).")
        return 0
    prepared = svc.prepare(to=args.to or "", pre=args.pre, force=args.force)
    if prepared.said:
        say(prepared.said)
        return 2 if prepared.said.startswith("Could not") else 0
    for line in plans.lines(prepared.plan, prepared.info):
        say(line)
    if not prepared.plan.ok:
        return 2
    if args.dry_run:
        say("Dry run: nothing was changed.")
        return 0
    if not args.yes and not _confirmed("This changes the install as listed above", plans.CONFIRM_WORD):
        say("Nothing was changed. Add --yes to go ahead without being asked." if not sys.stdin.isatty() else "Nothing was changed.")
        return 0 if not sys.stdin.isatty() else 1
    result = svc.run(prepared, say)
    if not result.ok:
        return 1
    say(f"Updated to {prepared.plan.target}. Restart Pokepod to run it." + ("" if result.doctor_ok else " The checks above found problems to look at."))
    for section in result.changes:
        say(f"\n## {section.name}" + (f" ({section.date})" if section.date else ""))
        print(section.body)
    return 0


def cmd_lock(args) -> int:
    cfg_path = _cfg_path(args)
    report = load_for_config(workspace_config.load(cfg_path))
    if report.rejected:
        for name, reason in sorted(report.rejected.items()):
            print(f"refused {name}: {reason}", file=sys.stderr)
        print("pokepod.lock not written: fix the plugins above first", file=sys.stderr)
        return 1
    lock_path = cfg_path.with_name("pokepod.lock")
    write_lock(lock_path, core=core_version(), plugin_api=PLUGIN_API_VERSION,
               plugins={name: (m.version, m.api, m.source) for name, m in report.manifests.items()})
    print(f"wrote {lock_path}: {len(report.loaded)} plugin(s) locked")
    return 0


def cmd_plugins_list(args) -> int:
    cfg_path = _cfg_path(args)
    cfg = workspace_config.load(cfg_path)
    report = load_for_config(cfg)
    installed = set(installed_names())
    names = sorted(set(cfg.plugins) | installed | set(report.rejected))
    if not names:
        print("no plugins installed or configured")
        return 0
    for name in names:
        if name in report.loaded:
            status = f"loaded {report.manifests[name].version}"
        elif name in report.rejected:
            status = f"refused: {report.rejected[name]}"
        elif name in cfg.plugins and not cfg.plugins[name].enabled:
            status = "disabled in the config"
        elif name not in installed:
            status = "configured but not installed"
        else:
            status = "installed, not enabled in the config"
        print(f"{name:24} {status}")
    return 0


def cmd_plugins_enable(args) -> int:
    """Turn on installed plugins in the config: the named ones, or every installed one with --all."""
    from pokepod.domain.workspace.config import PluginConfig
    cfg_path = _cfg_path(args)
    cfg = workspace_config.load(cfg_path)
    installed = set(installed_names())
    names = sorted(installed) if args.all else list(args.names)
    unknown = [n for n in names if n not in installed]
    if unknown or not names:
        print(f"not installed: {', '.join(unknown)}" if unknown else "name a plugin, or use --all", file=sys.stderr)
        return 1
    for name in names:
        current = cfg.plugins.get(name)
        cfg.plugins[name] = PluginConfig(enabled=True, settings=current.settings if current else {})
    workspace_config.save(cfg, cfg_path)
    print("enabled: " + ", ".join(names) + ". Run `pokepod upgrade` to create their tables.")
    return 0


def _plugin_commands(argv: list[str]) -> dict:
    """The commands the enabled plugins add. Read before parsing, so `pokepod <plugin command>` is known. An unreadable
    config adds none here; the command that needs it reports the error."""
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config")
    known, _ = pre.parse_known_args(argv)
    try:
        report = load_for_config(workspace_config.load(Path(known.config) if known.config else Container.default_config_path()))
    except ConfigError:
        return {}
    return dict(report.registry.commands)


class _Spelled:
    """A stream that spells each `pokepod ...` command in what is written to it so it runs from any shell (issue 130)."""

    def __init__(self, stream, entry):
        self._stream, self._entry = stream, entry

    def write(self, text):
        self._stream.write(commands.shown(text, self._entry) if isinstance(text, str) else text)
        return len(text)

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _spell_entry() -> commands.Entry:
    """How this install is started. A test replaces this to keep its output as the code wrote it."""
    return running_entry()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    entry = _spell_entry()
    saved = sys.stdout, sys.stderr
    if not entry.is_bare:  # what the terminal is told to run is what runs
        sys.stdout, sys.stderr = _Spelled(sys.stdout, entry), _Spelled(sys.stderr, entry)
    try:
        return _main(argv)
    finally:
        sys.stdout, sys.stderr = saved


def _main(argv: list[str]) -> int:
    try:
        args = build_parser(_plugin_commands(argv)).parse_args(argv)
        return args.func(args)
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except (NotCurrent, NewerDatabase) as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
