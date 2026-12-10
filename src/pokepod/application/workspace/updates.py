"""Updating Pokepod: what is newer, what moving to it would do, and doing it.

Three things, kept apart:

  check    ask where releases are published, say whether there is a newer one, remember what was found.
  prepare  turn "update to the newest" or "go to this tag" into a plan: the exact steps, and the reasons it would refuse.
  run      do the plan, one step at a time, and stop at the first step that fails with how to go back.

Nothing here installs anything by itself: `run` is only called after a person said yes (a typed word, `--yes`, or a button
that showed the plan first). The network, git and pip are behind ports, and the time is given, so tests run all of it with
fakes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from pokepod.application.ports.updates import Install, ReleaseSource, SourceUnavailable, UpdateStore
from pokepod.domain.workspace import release as rel
from pokepod.domain.workspace import update_plan as plans


@dataclass
class Check:
    current: str
    latest: Optional[rel.Release] = None
    verdict: str = "none"  # newer, same, older, none (no releases published yet), unknown (could not look, or an unreleased build)
    error: str = ""
    at: int = 0

    @property
    def newer(self) -> bool:
        return self.verdict == rel.NEWER


@dataclass
class Prepared:
    plan: plans.Plan
    info: plans.InstallInfo
    release: Optional[rel.Release] = None
    said: str = ""  # why there is nothing to do, when there is not


@dataclass
class Result:
    ok: bool = False
    backup: str = ""
    previous: str = ""
    failed: str = ""
    doctor_ok: bool = True
    changes: list = field(default_factory=list)
    rollback: list = field(default_factory=list)


class Updates:
    def __init__(self, *, source: ReleaseSource, install: Install, store: UpdateStore, current: Callable[[], str],
                 clock: Callable[[], float], backup: Callable[[], str],
                 raise_notice: Optional[Callable[..., None]] = None):
        self._source, self._install, self._store = source, install, store
        self._current, self._clock, self._backup = current, clock, backup
        self._raise = raise_notice

    # --- check -----------------------------------------------------------------------------------------------------------

    def check(self, *, pre: bool = False) -> Check:
        """Look at the published releases. Never raises: a failure is in `error`, in words."""
        now, current = int(self._clock()), self._current()
        try:
            found = rel.releases(self._source.fetch())
        except SourceUnavailable as e:
            self._store.save(checked_at=now, current=current, latest_tag="", latest_pre=False, error=str(e))
            return Check(current=current, verdict="unknown", error=str(e), at=now)
        latest = rel.pick(found, pre=pre)
        mine = rel.parse(current)
        if latest is None:
            verdict = "none"
        elif mine is None:
            verdict = "unknown"  # a build that is not from a release: nothing to compare with
        else:
            verdict = rel.compare(mine, latest.version)
        self._store.save(checked_at=now, current=current, latest_tag=latest.tag if latest else "",
                         latest_pre=bool(latest and latest.prerelease), error="")
        return Check(current=current, latest=latest, verdict=verdict, at=now)

    def last(self) -> Optional[dict]:
        return self._store.last()

    def announce(self, found: Check) -> bool:
        """One notice for each new version, never installing anything. Said once: dismissing it does not bring it back."""
        if not found.newer or found.latest is None or self._raise is None:
            return False
        seen = self._store.last() or {}
        if seen.get("notified_tag") == found.latest.tag:
            return False
        lines = rel.summary([rel.Section(found.latest.version, found.latest.tag, found.latest.published, found.latest.notes)], limit=3)
        said = f"Pokepod {found.latest.version} is available (you have {found.current}). Nothing was installed. "
        said += "What is new: " + "; ".join(lines.splitlines()[:3]) + ". " if lines else ""
        said += "Run `pokepod update` to see the steps first."
        self._raise("info", "update", said[:600], href="/settings/updates", link_text="See the update")
        self._store.mark_notified(found.latest.tag)
        return True

    # --- prepare ---------------------------------------------------------------------------------------------------------

    def prepare(self, *, to: str = "", pre: bool = False, force: bool = False, online: bool = True) -> Prepared:
        info = self._install.detect()
        current = self._current()
        chosen: Optional[rel.Release] = None
        if to:
            v = rel.parse(to)
            if v is None:
                return Prepared(plans.Plan(refusals=[f"{to!r} is not a release tag like v0.1.0a1."]), info)
            chosen = rel.Release(tag=v.tag, version=v, prerelease=v.is_pre)
            try:  # the release's notes, when it can be read; going to a tag needs no network
                chosen = next((r for r in rel.releases(self._source.fetch()) if r.version == v), chosen) if online else chosen
            except SourceUnavailable:
                pass
        else:
            found = self.check(pre=pre)
            if found.error:
                return Prepared(plans.Plan(), info, said=f"Could not look for a newer version: {found.error}")
            if found.latest is None:
                return Prepared(plans.Plan(), info, said="No release has been published yet, so there is nothing to update to.")
            if not found.newer:
                return Prepared(plans.Plan(), info, found.latest,
                                said=f"Pokepod {current} is up to date (the newest release is {found.latest.version}).")
            chosen = found.latest
        plan = plans.build(info, target=chosen.tag, current=current, force=force)
        mine = rel.parse(current)
        if mine is not None and chosen.version == mine and plan.ok and not to:
            return Prepared(plans.Plan(), info, chosen, said=f"Pokepod {current} is already installed.")
        if mine is not None and chosen.version < mine:
            plan.notes.append(f"{chosen.version} is older than {current}: this moves back.")
        if mine is not None and chosen.version == mine:
            plan.notes.append(f"{current} is already installed: this puts the checkout and the install back in step.")
        return Prepared(plan, info, chosen)

    # --- run -------------------------------------------------------------------------------------------------------------

    def run(self, prepared: Prepared, emit: Callable[[str], None]) -> Result:
        """Do the plan. `emit` is given each line to show. The first step that fails ends it, with how to go back."""
        plan, info = prepared.plan, prepared.info
        result = Result(previous=info.ref)
        for step in plan.steps:
            emit(f"-> {step.label}")
            if step.kind == plans.BACKUP:
                try:
                    result.backup = self._backup()
                except Exception as e:  # a backup that cannot be made stops the update before anything moves
                    return self._failed(result, info, step, f"the backup could not be made ({e})", emit)
                emit(f"   backup: {result.backup}")
                continue
            if step.argv:
                emit(f"   {step.command}")
            code, out = self._install.run(self._argv(step, info))
            if step.label.startswith("Check which version") and code == 0:
                got = (out or "").strip().split()[-1:] or [""]
                if prepared.release and rel.parse(got[0]) != prepared.release.version:
                    emit(f"   note: the install reports {got[0] or 'no version'}, not {prepared.release.version}. "
                         "Restart Pokepod; if it still differs, run the install step again.")
            if code != 0:
                if not step.fatal:
                    if step.argv[-1:] == ("doctor",):
                        result.doctor_ok = False
                    emit(_tail(out))
                    emit(f"   {step.label} reported problems (exit {code}); the update itself went ahead.")
                    continue
                return self._failed(result, info, step, _tail(out) or f"exit {code}", emit)
            if step.argv[-1:] == ("doctor",) or step.argv[-1:] == ("upgrade",):
                emit(_tail(out))
        result.ok = True
        text = self._install.changelog(info.root)
        mine, target = rel.parse(prepared.plan.current), prepared.release.version if prepared.release else None
        if text and target is not None:
            result.changes = rel.entries_between(text, mine if mine and mine < target else None, target)
        return result

    def _failed(self, result: Result, info: plans.InstallInfo, step: plans.Step, why: str, emit) -> Result:
        result.failed = step.label
        emit(f"FAILED: {step.label}")
        for line in (why or "").splitlines()[-12:]:
            emit(f"   {line}")
        result.rollback = plans.rollback_lines(info, previous=result.previous, backup=result.backup)
        for line in result.rollback:
            emit(line)
        return result

    @staticmethod
    def _argv(step: plans.Step, info: plans.InstallInfo) -> tuple:
        if step.kind == plans.POKEPOD:  # the new code, run in the environment it was just installed into
            return (info.python or "python", "-m", "pokepod") + tuple(step.argv[1:])
        return tuple(step.argv)


def _tail(out: str, lines: int = 25) -> str:
    rows = [r for r in (out or "").rstrip().splitlines()]
    return "\n".join(rows[-lines:])
