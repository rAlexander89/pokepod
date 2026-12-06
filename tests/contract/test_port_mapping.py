"""Each plugin-API contract method is checked against the class that implements it.

Status for each method:
  same  the implementing method has the contract's parameter names and the contract's parameter and return types
  gap   the implementing method differs; the note says why. The test fails if a gap starts to match, so the
        table is updated when the gap closes
  new   no implementation yet (impl is None)

The implementations live in pokepod.adapters.contracts. Each wraps existing code: the board, the forge, the git
workspace, the model port. Nothing here changes behavior.
"""

import inspect
import typing

import pytest

from pokepod import plugin_api as api
from pokepod.adapters.contracts.items import BoardItemSource
from pokepod.adapters.contracts.models import ModelPortRunner
from pokepod.adapters.contracts.source_control import ForgeSourceControl
from pokepod.adapters.contracts.workspace import GitWorkspaceAdapter
from pokepod_claude_code import ClaudeCodeRunner

SAME, GAP, NEW = "same", "gap", "new"

PROTOCOLS = {
    "ItemSource": api.ItemSource,
    "SourceControl": api.SourceControl,
    "Workspace": api.Workspace,
    "ModelRunner": api.ModelRunner,
    "AgentRunner": api.AgentRunner,
    "ToolLifecycle": api.ToolLifecycle,
}

# (protocol, contract method, implementing class, method name, status, note)
MAP = [
    ("ItemSource", "list_items", BoardItemSource, "list_items", SAME, "board queries"),
    ("ItemSource", "get_item", BoardItemSource, "get_item", SAME, "ticket repository"),
    ("ItemSource", "set_state", BoardItemSource, "set_state", SAME, "writes through the outbox"),
    ("ItemSource", "comment", BoardItemSource, "comment", SAME, "ticket comments"),
    ("ItemSource", "link", BoardItemSource, "link", SAME, "blocking links, synced to the tracker later"),

    ("SourceControl", "open_change", ForgeSourceControl, "open_change", SAME, "forge open_pr with a base"),
    ("SourceControl", "change_status", ForgeSourceControl, "change_status", SAME,
     "forge pr_status; approvals are not known, so approved is None"),
    ("SourceControl", "merge", ForgeSourceControl, "merge", SAME, "forge merge_pr"),
    ("SourceControl", "runs", ForgeSourceControl, "runs", SAME, "forge runs"),

    ("Workspace", "prepare", GitWorkspaceAdapter, "prepare", SAME, "git worktree"),
    ("Workspace", "release", None, None, NEW, "no release step: worktrees are kept between runs"),
    ("Workspace", "head", GitWorkspaceAdapter, "head", SAME, "git worktree head"),
    ("Workspace", "diff", GitWorkspaceAdapter, "diff", SAME, "git worktree diff"),
    ("Workspace", "push", GitWorkspaceAdapter, "push", SAME, "push returns PushResult"),

    ("ModelRunner", "complete", ModelPortRunner, "complete", SAME, "the model port; per-request model not supported"),

    ("AgentRunner", "run", ClaudeCodeRunner, "run", SAME,
     "the claude-code plugin's runner. The host's contract adapter (pokepod.adapters.contracts.agents) refuses a run "
     "with a gateway scope, since the contract has no field for it; tool grants are not enforced until the engine's "
     "dispatch exists"),

    ("ToolLifecycle", "setup", None, None, NEW, "no plugin lifecycle yet"),
    ("ToolLifecycle", "health", None, None, NEW, "no plugin lifecycle yet"),
    ("ToolLifecycle", "teardown", None, None, NEW, "no plugin lifecycle yet"),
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
