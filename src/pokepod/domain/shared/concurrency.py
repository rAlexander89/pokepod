"""How many agent runs may be in flight at once, as pure rules.

The person sets a total and, per role, a smaller number. The planner and the executor both ask `Limits.admit` whether
one more run may start, so the answer is the same wherever it is asked.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Roles that default to one run at a time even when the total is higher: a person opts in to more of them.
SINGLE_BY_DEFAULT = ("dev", "perf_review", "performance")

# Roles whose tools can run the tests (run_tests) or start the app (start_app). While a repo's tests are not marked safe
# to run in parallel, only one run of these at a time.
TEST_ROLES = ("dev", "perf_review", "qa", "performance")


# The roles the Settings page offers a limit for, in the order a ticket meets them.
ROLES = ("intake", "product", "staff", "dev", "pr_review", "perf_review", "qa", "performance", "pr_agent", "triage", "estimator", "qa_planner", "retro")


@dataclass(frozen=True)
class Limits:
    total: int = 1
    per_role: dict = field(default_factory=dict)  # role -> its own limit, never above the total
    tests_safe: bool = False  # the person said the tests and the app can run in parallel in every linked repo

    def limit_for(self, role: str) -> int:
        own = self.per_role.get(role)
        if own is None:
            own = 1 if role in SINGLE_BY_DEFAULT else self.total
        return max(1, min(own, self.total))

    def admit(self, role: str, key: str, running, related=()) -> str | None:
        """Why one more `role` run on `key` may not start now, or None when it may.

        `running` is the (role, key) pairs in flight. `related` are the keys of tickets on the same stack, or that
        are prerequisites or dependents of this one: they never run together, whatever the limits say."""
        running = list(running)
        keys = [k for _, k in running]
        if key in keys:
            return f"{key} already has a run in flight"
        clash = next((k for k in related if k in keys), None)
        if clash is not None:
            return f"waiting for {clash}: it is on the same stack or a prerequisite, and those never run together"
        if len(running) >= self.total:
            return f"{len(running)} of {self.total} runs in flight (agents.max_concurrent_runs is {self.total})"
        same = [k for r, k in running if r == role]
        if len(same) >= self.limit_for(role):
            if role == "dev" and self.limit_for(role) == 1:
                return f"dev is busy with {same[0]}"
            return (f"{len(same)} of {self.limit_for(role)} {role} runs in flight "
                    f"(agents.max_concurrent.{role} is {self.limit_for(role)})")
        if not self.tests_safe and role in TEST_ROLES:
            other = next((k for r, k in running if r in TEST_ROLES), None)
            if other is not None:
                return (f"tests and the app are not marked safe to run in parallel: waiting for the run on {other} "
                        "(agents.parallel_safe_repos)")
        return None


def vet(total, per_role: dict | None = None) -> tuple[int, dict, list[str]]:
    """The settings a person typed, made usable: (total, per-role limits, messages saying what was changed).

    A total below 1 becomes 1. A per-role limit above the total is lowered to the total, below 1 is dropped. The person
    is told each time."""
    messages: list[str] = []
    try:
        total = int(total)
    except (TypeError, ValueError):
        messages.append(f"the total must be a whole number, got {total!r}: using 1")
        total = 1
    if total < 1:
        messages.append(f"the total must be at least 1, got {total}: using 1")
        total = 1
    clean: dict = {}
    for role, value in (per_role or {}).items():
        try:
            n = int(value)
        except (TypeError, ValueError):
            messages.append(f"the {role} limit must be a whole number, got {value!r}: ignored")
            continue
        if n < 1:
            messages.append(f"the {role} limit must be at least 1, got {n}: ignored")
        elif n > total:
            messages.append(f"the {role} limit {n} is above the total {total}: using {total}")
            clean[role] = total
        else:
            clean[role] = n
    return total, clean, messages
