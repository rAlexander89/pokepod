"""The plugin API: the only part of `pokepod` a plugin may import.

It holds generic contracts only. It names no vendor and no stage, and it imports only the standard library, so it can
ship as its own distribution. Its version is separate from the core's; see `API_VERSION`.

Pre-1.0: names and signatures may still change, and the snapshot test (tests/contract/test_plugin_api_snapshot.py)
records each change.
"""

from .errors import ContractError
from .host import Host, Plugin
from .hooks import GuardDecision, ModelInterceptor, TransitionGuard, TransitionProposal
from .manifest import Manifest, ToolSpec
from .models import MODELS
from . import claude_lock
from .skills import Skill, find_skills, user_skills_dir
from .versions import satisfies
from .ports import (
    AgentDefinitions, AgentRunner, ItemSource, ModelRunner, SourceControl, SprintManager, ToolLifecycle, TrackerClient, Workspace,
)
from .records import (
    DEFAULT_WORKFLOW_ID,
    AgentRunRequest, AgentRunResult, Change, ChangeStatus, Event, Health, Item, ItemRef, Message, ModelRequest,
    ModelResponse, PushResult, RunRecord, SettingField, ToolGrant, Usage, WorkflowRef,
)

API_VERSION = "0.1"

EVENT_ITEM_TRANSITIONED = "item.transitioned"
EVENT_CHANGE_OPENED = "change.opened"
EVENT_MODEL_CALLED = "model.called"
EVENT_RUN_FINISHED = "run.finished"
EVENT_PROVIDER_FAILED = "provider.failed"

__all__ = [
    "API_VERSION", "DEFAULT_WORKFLOW_ID",
    "Host", "Plugin", "satisfies",
    "AgentRunRequest", "AgentRunResult", "AgentRunner",
    "AgentDefinitions", "Change", "ChangeStatus", "ContractError",
    "EVENT_CHANGE_OPENED", "EVENT_ITEM_TRANSITIONED", "EVENT_MODEL_CALLED", "EVENT_PROVIDER_FAILED",
    "EVENT_RUN_FINISHED",
    "Event", "GuardDecision", "Health", "Item", "ItemRef", "ItemSource",
    "Manifest", "Message", "ModelInterceptor", "ModelRequest", "ModelResponse", "ModelRunner",
    "PushResult", "RunRecord", "SettingField", "Skill", "SourceControl", "SprintManager", "ToolGrant", "ToolLifecycle", "ToolSpec", "TrackerClient",
    "TransitionGuard", "TransitionProposal", "Usage", "Workspace", "WorkflowRef",
    "find_skills", "user_skills_dir", "claude_lock", "MODELS",
]
