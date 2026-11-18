"""The plugin API: the only part of `wf` a bundle may import.

It holds generic contracts only. It names no vendor and no stage, and it imports only the standard library, so it can
ship as its own distribution. Its version is separate from the core's; see `API_VERSION`.

Pre-1.0: names and signatures may still change, and the snapshot test (tests/contract/test_plugin_api_snapshot.py)
records each change.
"""

from .errors import ContractError
from .hooks import GuardDecision, ModelInterceptor, TransitionGuard, TransitionProposal
from .manifest import Manifest, ToolSpec
from .ports import (
    AgentRunner, ItemSource, ModelRunner, SourceControl, ToolLifecycle, Workspace,
)
from .records import (
    AgentRunRequest, AgentRunResult, Change, ChangeStatus, Event, Health, Item, ItemRef, Message, ModelRequest,
    ModelResponse, PushResult, RunRecord, ToolGrant, Usage, WorkflowRef,
)

API_VERSION = "0.1"

EVENT_ITEM_TRANSITIONED = "item.transitioned"
EVENT_CHANGE_OPENED = "change.opened"
EVENT_MODEL_CALLED = "model.called"
EVENT_RUN_FINISHED = "run.finished"
EVENT_PROVIDER_FAILED = "provider.failed"

__all__ = [
    "API_VERSION",
    "AgentRunRequest", "AgentRunResult", "AgentRunner",
    "Change", "ChangeStatus", "ContractError",
    "EVENT_CHANGE_OPENED", "EVENT_ITEM_TRANSITIONED", "EVENT_MODEL_CALLED", "EVENT_PROVIDER_FAILED",
    "EVENT_RUN_FINISHED",
    "Event", "GuardDecision", "Health", "Item", "ItemRef", "ItemSource",
    "Manifest", "Message", "ModelInterceptor", "ModelRequest", "ModelResponse", "ModelRunner",
    "PushResult", "RunRecord", "SourceControl", "ToolGrant", "ToolLifecycle", "ToolSpec",
    "TransitionGuard", "TransitionProposal", "Usage", "Workspace", "WorkflowRef",
]
