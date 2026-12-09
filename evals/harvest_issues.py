"""Turn closed GitHub issues into eval cases.

    python evals/harvest_issues.py list                      # which issues have a fix we can replay
    python evals/harvest_issues.py verify 80 --python PY     # prove the case: tests fail before the fix, pass after

A case is the issue text (the ticket an agent is given), the commit before the fix (where it starts), and the tests the
fix added (the check it never sees). Only a case that `verify` proves is worth scoring an agent on.

Needs `git` and `gh` in a clone of the repo. Cases are written to evals/cases/, which git ignores: an issue from a
private repo must not end up in a commit.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path

CASES = Path(__file__).resolve().parent / "cases"
TEST_FILE = re.compile(r"(^|/)(tests?/.*test_[^/]*\.py)$")


def run(*cmd: str, cwd: Path | None = None) -> str:
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout


def referenced(text: str) -> set[int]:
    """Issue numbers a pull request or commit says it fixes: "closes #3", "issue 3", "issues 75 to 78"."""
    found: set[int] = set()
    for first, last in re.findall(r"(?i)\bissues? *#?(\d+) *(?:to|-|–) *#?(\d+)", text):
        found |= set(range(int(first), int(last) + 1))
    found |= {int(n) for n in re.findall(r"(?i)\b(?:closes?|closed|fix(?:es|ed)?|resolves?|issue) +#?(\d+)", text)}
    return found


def candidates() -> list[dict]:
    issues = {i["number"]: i for i in json.loads(run(
        "gh", "issue", "list", "--state", "closed", "--limit", "500", "--json", "number,title,body"))}
    pulls = json.loads(run("gh", "pr", "list", "--state", "merged", "--limit", "500",
                           "--json", "number,title,body,mergeCommit,headRefName"))
    out: dict[int, dict] = {}
    for pr in sorted(pulls, key=lambda p: p["number"]):
        merge = (pr["mergeCommit"] or {}).get("oid")
        if not merge:
            continue
        try:  # the commit messages come from git: asking GitHub for them hits its query size limit
            commits = run("git", "log", "--format=%B", f"{merge}^1..{merge}")
            files = run("git", "diff", "--name-only", f"{merge}^1", merge).split()
        except subprocess.CalledProcessError:
            continue  # the merge is not in this clone
        said = "\n".join([pr["title"], pr["body"] or "", pr["headRefName"].replace("-", " "), commits])
        fixes = sorted(referenced(said) & set(issues))
        tests = [f for f in files if TEST_FILE.search(f)]
        for number in fixes:
            out[number] = {"issue": number, "title": issues[number]["title"], "body": issues[number]["body"] or "",
                           "pr": pr["number"], "fix": merge, "tests": tests, "shares_pr_with": [n for n in fixes if n != number],
                           "files_changed": len(files)}
    return [out[n] for n in sorted(out)]


def kind(case: dict) -> str:
    if not case["tests"]:
        return "judge only: the fix added no test"
    if case["shares_pr_with"]:
        return "needs splitting: one fix for several issues"
    return "replayable"


def tests_pass(commit: str, case: dict, python: str) -> bool:
    """Run the fix's tests against the code at `commit`, in a throwaway worktree."""
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "tree"
        run("git", "worktree", "add", "-q", "--detach", str(tree), commit)
        try:
            present = []
            for name in case["tests"]:
                try:
                    content = run("git", "show", f"{case['fix']}:{name}")
                except subprocess.CalledProcessError:
                    continue  # the fix removed it
                (tree / name).parent.mkdir(parents=True, exist_ok=True)
                (tree / name).write_text(content)
                present.append(name)
            path = ":".join([str(tree / "src"), str(tree)] + [str(p) for p in (tree / "plugins").glob("*/*")])
            result = subprocess.run([python, "-W", "ignore", "-m", "pytest", "-q", "-p", "no:cacheprovider", *present],
                                    cwd=tree, env={"PYTHONPATH": path, "PYTHONDONTWRITEBYTECODE": "1",
                                                   "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                                                   "HOME": tmp}, capture_output=True, timeout=900)
            return result.returncode == 0
        finally:
            run("git", "worktree", "remove", "--force", str(tree))


def verify(case: dict, python: str) -> dict:
    after = tests_pass(case["fix"], case, python)
    before = tests_pass(f"{case['fix']}^1", case, python)
    return {"pass_after_fix": after, "pass_before_fix": before, "proven": after and not before}


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = args.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    check = sub.add_parser("verify")
    check.add_argument("issues", type=int, nargs="+")
    check.add_argument("--python", default="python3", help="a Python that has the repo's test dependencies")
    given = args.parse_args()
    found = candidates()
    if given.command == "list":
        for c in found:
            print(f"#{c['issue']:<4} PR #{c['pr']:<4} {len(c['tests']):2} tests  {kind(c):45} {c['title'][:60]}")
        print(f"\n{len(found)} issues traced to a fix; {sum(kind(c) == 'replayable' for c in found)} replayable as they are")
    else:
        CASES.mkdir(exist_ok=True)
        for c in (c for c in found if c["issue"] in given.issues):
            result = verify(c, given.python)
            print(f"#{c['issue']}: {result}")
            (CASES / f"issue-{c['issue']}.json").write_text(json.dumps(
                {**c, "start": f"{c['fix']}^1", "verified": result}, indent=2))
