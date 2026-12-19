"""Provider-independent agent adapter contracts and registry."""

from .contracts import (
    AgentAdapter,
    AgentArtifact,
    AgentCapabilities,
    AgentError,
    AgentProgress,
    AgentRegistrationError,
    AgentResult,
    AgentTaskRequest,
    AgentTimeoutError,
    UnsupportedAgentOperationError,
)
from .registry import AgentAdapterRegistry
from .local import LocalModelAgent
from .workspace import AgentWorkspaceError, TaskWorkspace
from .research import (
    PermissionCheckedResearchTools,
    PublicResearchWorkflow,
    PublicSource,
    ResearchPermissionDenied,
    ResearchReport,
    SourceCitation,
)

__all__ = [
    "AgentAdapter", "AgentAdapterRegistry", "AgentArtifact", "AgentCapabilities",
    "AgentError", "AgentProgress", "AgentRegistrationError", "AgentResult",
    "AgentTaskRequest", "AgentTimeoutError", "UnsupportedAgentOperationError",
    "AgentWorkspaceError", "LocalModelAgent", "TaskWorkspace",
    "PermissionCheckedResearchTools", "PublicResearchWorkflow", "PublicSource",
    "ResearchPermissionDenied", "ResearchReport", "SourceCitation",
]

