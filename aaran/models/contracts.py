"""Provider-neutral model request and response contracts."""

from dataclasses import dataclass, field
from typing import Any, Mapping


# Capabilities which describe the adapter protocol itself. Other capability
# names may describe what a particular model is suitable for (coding, research,
# reasoning, and so on); those remain model metadata.
PROVIDER_API_CAPABILITIES = frozenset({"chat", "json_output", "tool_calling"})


@dataclass(frozen=True)
class ProviderCapabilities:
    """Common adapter features plus provider-specific namespaced metadata."""

    supported: frozenset[str]
    extensions: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def __post_init__(self):
        supported = frozenset(self.supported)
        if any(not isinstance(item, str) or not item.strip() for item in supported):
            raise ValueError("Provider capability names must be non-empty strings.")
        if not isinstance(self.extensions, Mapping):
            raise ValueError("Provider capability extensions must be a namespace mapping.")
        for namespace, values in self.extensions.items():
            if not isinstance(namespace, str) or not namespace.strip() or "." in namespace:
                raise ValueError("Provider capability extension namespaces must be non-empty names.")
            if not isinstance(values, Mapping):
                raise ValueError("Each provider capability extension must be a mapping.")
        object.__setattr__(self, "supported", supported)

    def supports(self, required):
        return frozenset(required).issubset(self.supported)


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
    required_data_boundary: str | None = None
    response_schema: dict[str, Any] | None = None

    def __post_init__(self):
        if self.response_schema is not None and (
            not self.json_mode or not isinstance(self.response_schema, dict)
        ):
            raise ValueError("A response schema requires JSON mode and an object schema.")
        if self.required_data_boundary not in {None, "local", "remote"}:
            raise ValueError("required_data_boundary must be 'local', 'remote', or None.")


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


class ProviderRegistrationError(ModelError):
    """A provider adapter could not be registered or initialized safely."""


class ModelSelectionError(ModelError):
    pass


class ModelPermissionDenied(ModelError):
    pass


class ModelQuotaExceeded(ModelError):
    pass
