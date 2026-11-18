"""Each plugin-API contract method is mapped to the existing code that does the same job, and the mapping is checked.

Status for each method:
  same  the existing method has the contract's parameter names and the contract's parameter and return types
  gap   the existing method exists but differs; the reason is in the note. Phase 3 closes each gap, and the
        test then fails until the status is changed to "same", so the table cannot drift from the code
  new   no existing equivalent (impl is None)

Nothing here changes behavior. It records what must change, and proves the record is accurate.
"""
import inspect
import typing

import pytest

from wf import plugin_api as api
from wf.adapters.forge.forge import GitHub
from wf.adapters.model.claude_code import ClaudeCodeModel
from wf.adapters.persistence.sqlite.board import SqliteTicketRepository
from wf.adapters.persistence.sqlite.board_queries import SqliteBoardQueries
from wf.adapters.runner.claude_code import ClaudeCodeRunner
from wf.adapters.workspace.git import GitWorkspace

SAME, GAP, NEW = "same", "gap", "new"

PROTOCOLS = {
    "ItemSource": api.ItemSource,
    "SourceControl": api.SourceControl,
    "Workspace": api.Workspace,
    "ModelRunner": api.ModelRunner,
    "AgentRunner": api.AgentRunner,
    "ToolLifecycle": api.ToolLifecycle,
}

# (protocol, contract method, existing class, existing method, status, note)
MAP = [
    ("ItemSource", "list_items", SqliteBoardQueries, "active_board", GAP,
     "no workflow argument; returns dicts, not Item records"),
    ("ItemSource", "get_item", SqliteTicketRepository, "get", GAP,
     "takes key, not ItemRef; returns the domain Ticket"),
    ("ItemSource", "set_state", SqliteTicketRepository, "set_jira_status", GAP,
     "writes a tracker status name, not a workflow state; takes key, not ItemRef"),
    ("ItemSource", "comment", SqliteTicketRepository, "add_comment", GAP,
     "extra arguments origin, author and at; takes key, not ItemRef; returns an int id"),
    ("ItemSource", "link", SqliteTicketRepository, "link_blocks", GAP,
     "parameters are prerequisite and dependent, as keys, not ItemRefs"),

    ("SourceControl", "open_change", GitHub, "open_pr", GAP,
     "takes a branch name, not head and base; returns a URL string, not Change"),
    ("SourceControl", "change_status", GitHub, "pr_status", GAP,
     "takes a URL, not Change; returns a dict, not ChangeStatus"),
    ("SourceControl", "merge", GitHub, "merge_pr", GAP,
     "takes a URL, not Change"),
    ("SourceControl", "runs", GitHub, "runs", GAP,
     "parameter is branch, not ref; returns dicts, not RunRecord"),

    ("Workspace", "prepare", GitWorkspace, "ensure_worktree", GAP,
     "takes key, not ItemRef"),
    ("Workspace", "release", None, None, NEW,
     "no release step exists; worktrees are kept between runs"),
    ("Workspace", "head", GitWorkspace, "worktree_head", GAP,
     "takes key, not ItemRef"),
    ("Workspace", "diff", GitWorkspace, "diff_text", GAP,
     "takes key, not ItemRef"),
    ("Workspace", "push", GitWorkspace, "push_branch", GAP,
     "returns a (bool, str) tuple, not PushResult"),

    ("ModelRunner", "complete", ClaudeCodeModel, "complete", GAP,
     "same names; takes and returns the domain's ModelRequest and ModelResponse"),

    ("AgentRunner", "run", ClaudeCodeRunner, "run", GAP,
     "same names; takes the domain's AgentRunRequest and returns RunResult, not AgentRunResult"),

    ("ToolLifecycle", "setup", None, None, NEW, "no bundle lifecycle exists yet"),
    ("ToolLifecycle", "health", None, None, NEW, "no bundle lifecycle exists yet"),
    ("ToolLifecycle", "teardown", None, None, NEW, "no bundle lifecycle exists yet"),
]


def contract_methods():
    for pname, proto in PROTOCOLS.items():
        for name, fn in vars(proto).items():
            if callable(fn) and not name.startswith("_"):
                yield pname, name


def _params(fn):
    return [p for p in inspect.signature(fn).parameters if p != "self"]


def matches(contract_fn, impl_fn) -> bool:
    """True when names, order, and resolved types all agree."""
    if _params(contract_fn) != _params(impl_fn):
        return False
    want, have = typing.get_type_hints(contract_fn), typing.get_type_hints(impl_fn)
    return want == have


def test_every_contract_method_has_a_mapping():
    mapped = {(p, m) for p, m, *_ in MAP}
    assert mapped == set(contract_methods()), (
        f"unmapped: {sorted(set(contract_methods()) - mapped)}; stale: {sorted(mapped - set(contract_methods()))}")


def test_no_mapping_is_duplicated():
    keys = [(p, m) for p, m, *_ in MAP]
    assert len(keys) == len(set(keys))


@pytest.mark.parametrize("entry", MAP, ids=lambda e: f"{e[0]}.{e[1]}")
def test_the_existing_method_exists_unless_new(entry):
    protocol, method, cls, impl_name, status, note = entry
    assert status in (SAME, GAP, NEW)
    if status == NEW:
        assert cls is None and impl_name is None, "a new method has no existing implementation"
        return
    assert callable(getattr(cls, impl_name, None)), f"{cls.__name__}.{impl_name} is missing"


@pytest.mark.parametrize("entry", [e for e in MAP if e[4] != NEW], ids=lambda e: f"{e[0]}.{e[1]}")
def test_the_recorded_status_is_true(entry):
    """A 'same' entry must match the contract exactly. A 'gap' entry must still differ, so closing a gap forces an
    update to this table."""
    protocol, method, cls, impl_name, status, note = entry
    contract_fn = getattr(PROTOCOLS[protocol], method)
    impl_fn = getattr(cls, impl_name)
    agree = matches(contract_fn, impl_fn)
    if status == SAME:
        assert agree, f"{protocol}.{method} is marked same but differs from {cls.__name__}.{impl_name}"
    else:
        assert not agree, (f"{protocol}.{method} now matches {cls.__name__}.{impl_name}: "
                           "change its status to 'same' and remove the note")
