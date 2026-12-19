"""Codex App Server integration for AARAN."""

from .app_server import AppServerClient, CodexProtocolError, CodexServerError
from .approvals import PermissionManagerBridge
from .executor import CodexTaskExecutor
from .patches import (
    FileChange,
    PatchApproval,
    PatchApplicationService,
    PatchError,
    PatchProposal,
    PatchApplyResult,
    build_patch_proposal,
)
from .workspace import DisposableWorkspace, WorkspaceError

__all__ = [
    "AppServerClient",
    "CodexProtocolError",
    "CodexServerError",
    "PermissionManagerBridge",
    "CodexTaskExecutor",
    "DisposableWorkspace",
    "FileChange",
    "PatchApproval",
    "PatchApplicationService",
    "PatchApplyResult",
    "PatchError",
    "PatchProposal",
    "WorkspaceError",
    "build_patch_proposal",
]
