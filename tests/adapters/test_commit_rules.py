"""Agent commits pass the repo's own commit rules (issue 80). A fake repo, no real husky."""
import subprocess

import pytest

from pokepod.adapters.runner.commits import BranchRewriter, CommitError
from pokepod.adapters.runner.toolbox import WorktreeToolbox
from pokepod.adapters.workspace.git import GitWorkspace
from pokepod.domain.delivery import commit_format
from pokepod.domain.workspace.config import Config
from pokepod.entrypoints.gateway import TOOLS
from tests.builders import git, make_repo

RCC = """module.exports = {
  // header-max-length: [2, 'always', 999] is only a comment
  plugins: [ticketPlugin],
  rules: {
    'header-max-length': [2, 'always', 50],
    'body-max-line-length': [2, 'always', 72],
    'scope-empty': [2, 'always'],
    'subject-no-ticket': [2, 'always'],
    'ticket-trailer-key': [2, 'always', ['Refs', 'Closes']],
  },
};
"""
LONG = ("EITQ-1: Upgrade the System.Text.Json package in the comms project to the patched release\n\n"
        "The transitive version pulled in by the old SDK has a known issue that this release fixes, so pin it directly.")


def work(tmp_path, config=RCC, key="EITQ-1"):
    repo = make_repo(tmp_path / "repo")
    if config:
        (repo / "commitlint.config.js").write_text(config)
        git(["add", "-A"], repo)
        git(["commit", "-qm", "chore: add commit rules"], repo)
    git(["checkout", "-q", "-b", f"pp-{key}"], repo)
    (repo / "app.txt").write_text("v2\n")
    return repo


def message(repo, ref="HEAD"):
    return git(["log", "-1", "--format=%B", ref], repo).strip()


def check(text):
    header, *rest = text.split("\n")
    assert len(header) <= 50 and "EITQ" not in header and "(" not in header
    assert text.split("\n\n")[-1] == "Refs: EITQ-1"
    assert all(len(line) <= 72 for line in rest)


def test_a_long_message_is_made_to_pass_the_repo_s_rules(tmp_path):
    repo = work(tmp_path)
    box = WorktreeToolbox(worktree=repo, key="EITQ-1")
    box.commit(LONG)
    check(message(repo))
    assert message(repo).startswith("chore: upgrade the System.Text.Json")
    assert "patched release." in " ".join(message(repo).split())  # what was cut from the header is kept below
    assert "Refs: EITQ-1" in box.commit_record() and "commitlint.config.js" in box.commit_record()
    assert "Do not put the ticket key" in box.commit_rules() and "at most 50" in box.commit_rules()


def test_no_config_uses_the_default_and_the_key_style_is_as_before(tmp_path):
    repo = work(tmp_path, config="")
    WorktreeToolbox(worktree=repo, key="EITQ-1").commit("Add search")
    assert message(repo) == "feat: add search\n\nRefs: EITQ-1"
    (repo / "app.txt").write_text("v3\n")
    WorktreeToolbox(worktree=repo, key="EITQ-1", commit_style="key").commit("Add search")
    assert message(repo) == "EITQ-1: Add search"


@pytest.mark.parametrize("said", ["fix(EITQ-1): the search box", "EITQ-1: fix: the search box", "fix: the search box (EITQ-1)",
                                  "[EITQ-1] fix: the search box"])
def test_the_key_leaves_the_first_line_however_it_was_written(said):
    assert commit_format.build("EITQ-1", said, commit_format.Rules()) == "fix: the search box\n\nRefs: EITQ-1"


def test_what_cannot_be_made_to_pass_names_the_rule_and_commits_nothing(tmp_path):
    repo = work(tmp_path, config="module.exports = {rules: {'scope-empty': [2, 'never']}}")
    before = git(["rev-parse", "HEAD"], repo)
    with pytest.raises(CommitError, match="scope-empty"):
        WorktreeToolbox(worktree=repo, key="EITQ-1").commit("feat: add search")
    assert git(["rev-parse", "HEAD"], repo) == before
    assert git(["diff", "--cached", "--name-only"], repo) == ""


def test_a_config_too_custom_to_read_falls_back_and_says_so():
    rules = commit_format.read({"commitlint.config.js": "module.exports = require('./our-rules')"})
    assert rules.header_max == 72 and "too custom to read" in rules.summary()
    assert commit_format.read({"package.json": '{"commitlint": {"rules": {"header-max-length": [2, "always", 60]}}}'}).header_max == 60
    assert commit_format.read({".commitlintrc.yml": "rules:\n  header-max-length: [2, always, 55]\n"}).header_max == 55


def test_rewrites_squashes_and_merges_use_the_same_format(tmp_path):
    repo = work(tmp_path)
    box = WorktreeToolbox(worktree=repo, key="EITQ-1")
    box.commit("fix: one")
    box.reword_commit(LONG)
    check(message(repo))
    (repo / "app.txt").write_text("v3\n")
    box.commit("fix: two")
    box.squash_branch(LONG)
    check(message(repo))
    check(GitWorkspace(repo)._merge_message(repo, "EITQ-1"))


def test_a_trailer_counts_as_naming_the_ticket_and_a_missing_one_is_added(tmp_path):
    repo = work(tmp_path)
    git(["update-ref", "refs/remotes/origin/main", "main"], repo)
    WorktreeToolbox(worktree=repo, key="EITQ-1").commit("fix: one")
    assert GitWorkspace(repo).stray_commits("EITQ-1") == (True, [])
    (repo / "app.txt").write_text("v3\n")
    git(["commit", "-qam", "by hand"], repo)
    assert GitWorkspace(repo).stray_commits("EITQ-1") == (False, ["by hand"])
    assert BranchRewriter(repo, "EITQ-1").add_the_key() == 1
    assert message(repo) == "chore: by hand\n\nRefs: EITQ-1"
    assert GitWorkspace(repo).stray_commits("EITQ-1") == (True, [])


def test_the_tool_says_the_key_is_added_and_the_setting_is_kept_per_repo():
    assert "adds the ticket key itself" in next(t["description"] for t in TOOLS if t["name"] == "commit")
    c = Config()
    c.add_repo("api", "/tmp/api")
    c.set_commit_style("api", "key")
    assert Config.from_dict(c.to_dict()).repos[0].commits == "key"
