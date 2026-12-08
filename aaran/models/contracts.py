"""Provider-neutral model request and response contracts."""

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ModelRequest:
    messages: list[Any]
    task_type: str = "general_chat"
    required_capabilities: frozenset[str] = frozenset({"chat"})
    model_override: str | None = None
    json_mode: bool = False
    sensitive: bool = True
    timeout_seconds: float = 60.0
    max_output_tokens: int = 1024
    tools: list[Any] = field(default_factory=list)


@dataclass
class ModelToolCall:
    name: str
    arguments: dict[str, Any]
    call_id: str | None = None


@dataclass
class ModelUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    estimated_cost_usd: float | None = None


@dataclass
class ModelResponse:
    text: str
    provider_id: str
    model_id: str
    usage: ModelUsage = field(default_factory=ModelUsage)
    tool_calls: list[ModelToolCall] = field(default_factory=list)
    raw_message: Any = None
    latency_seconds: float | None = None


class ModelError(RuntimeError):
    pass


class ModelProviderError(ModelError):
    def __init__(self, provider_id, message, retryable=False, status_code=None):
        super().__init__(f"{provider_id}: {message}")
        self.provider_id = provider_id
        self.retryable = retryable
        self.status_code = status_code


class ModelSelectionError(ModelError):
    pass


class ModelPermissionDenied(ModelError):
    pass


class ModelQuotaExceeded(ModelError):
    pass
