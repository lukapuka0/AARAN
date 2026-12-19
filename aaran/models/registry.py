"""Provider/model metadata registry loaded from workspace configuration."""

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any

from .contracts import ProviderCapabilities, ProviderRegistrationError


_IDENTIFIER = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}$")
_ENVIRONMENT_NAME = re.compile(r"^[A-Z_][A-Z0-9_]*$")


def _validate_extensions(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} extensions must be an object keyed by namespace.")
    for namespace, metadata in value.items():
        if not isinstance(namespace, str) or not namespace.strip() or "." in namespace:
            raise ValueError(f"{label} extension namespaces must be non-empty names.")
        if not isinstance(metadata, dict):
            raise ValueError(f"{label} extension metadata must be an object.")
    return dict(value)


def _string_set(value, label):
    if not isinstance(value, (list, tuple, set, frozenset)):
        raise ValueError(f"{label} must be an array of strings.")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"{label} must contain only non-empty strings.")
    return frozenset(value)


@dataclass
class ProviderSpec:
    provider_id: str
    adapter: str
    enabled: bool
    local: bool
    base_url: str | None = None
    api_key_env: str | None = None
    config: dict[str, Any] = field(default_factory=dict)
    extensions: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.provider_id, str) or not _IDENTIFIER.fullmatch(self.provider_id):
            raise ValueError("Provider id must be a non-empty identifier.")
        if not isinstance(self.adapter, str) or not _IDENTIFIER.fullmatch(self.adapter):
            raise ValueError(f"Provider {self.provider_id} has an invalid adapter id.")
        if not isinstance(self.enabled, bool) or not isinstance(self.local, bool):
            raise ValueError(f"Provider {self.provider_id} enabled/local values must be booleans.")
        if self.base_url is not None and (
            not isinstance(self.base_url, str)
            or not self.base_url.startswith(("http://", "https://"))
        ):
            raise ValueError(f"Provider {self.provider_id} base_url must be an HTTP(S) URL.")
        if self.api_key_env is not None and (
            not isinstance(self.api_key_env, str)
            or not _ENVIRONMENT_NAME.fullmatch(self.api_key_env)
        ):
            raise ValueError(f"Provider {self.provider_id} api_key_env must be an environment variable name.")
        if not isinstance(self.config, dict):
            raise ValueError(f"Provider {self.provider_id} configuration must be an object.")
        self.extensions = _validate_extensions(self.extensions, f"Provider {self.provider_id}")


@dataclass
class ModelSpec:
    model_id: str
    provider_id: str
    model_name: str
    capabilities: frozenset[str]
    enabled: bool = True
    available: bool = True
    context_limit: int | None = None
    input_cost_per_million: float | None = None
    output_cost_per_million: float | None = None
    quality: int = 3
    speed: int = 3
    task_types: frozenset[str] = frozenset()
    configuration: dict[str, Any] = field(default_factory=dict)
    extensions: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.model_id, str) or not _IDENTIFIER.fullmatch(self.model_id):
            raise ValueError("Model id must be a non-empty identifier.")
        if not isinstance(self.provider_id, str) or not _IDENTIFIER.fullmatch(self.provider_id):
            raise ValueError(f"Model {self.model_id} has an invalid provider id.")
        if not isinstance(self.model_name, str) or not self.model_name.strip():
            raise ValueError(f"Model {self.model_id} must have a model_name.")
        self.capabilities = _string_set(self.capabilities, f"Model {self.model_id} capabilities")
        self.task_types = _string_set(self.task_types, f"Model {self.model_id} task_types")
        if not isinstance(self.enabled, bool) or not isinstance(self.available, bool):
            raise ValueError(f"Model {self.model_id} enabled/available values must be booleans.")
        if isinstance(self.quality, bool) or not isinstance(self.quality, int) or not 1 <= self.quality <= 5:
            raise ValueError(f"Model {self.model_id} quality must be an integer from 1 to 5.")
        if isinstance(self.speed, bool) or not isinstance(self.speed, int) or not 1 <= self.speed <= 5:
            raise ValueError(f"Model {self.model_id} speed must be an integer from 1 to 5.")
        if self.context_limit is not None and (
            isinstance(self.context_limit, bool)
            or not isinstance(self.context_limit, int)
            or self.context_limit <= 0
        ):
            raise ValueError(f"Model {self.model_id} context_limit must be a positive integer.")
        for rate_name in ("input_cost_per_million", "output_cost_per_million"):
            rate = getattr(self, rate_name)
            if rate is not None and (
                isinstance(rate, bool) or not isinstance(rate, (int, float)) or rate < 0
            ):
                raise ValueError(f"Model {self.model_id} {rate_name} must be a non-negative number.")
        if not isinstance(self.configuration, dict):
            raise ValueError(f"Model {self.model_id} configuration must be an object.")
        self.extensions = _validate_extensions(self.extensions, f"Model {self.model_id}")

    def estimate_cost(self, input_tokens, output_tokens):
        if self.input_cost_per_million is None or self.output_cost_per_million is None:
            return None
        input_count = int(input_tokens or 0)
        output_count = int(output_tokens or 0)
        return (
            input_count * self.input_cost_per_million
            + output_count * self.output_cost_per_million
        ) / 1_000_000


class ModelRegistry:
    def __init__(self, providers, models, default_model_id=None):
        provider_list = list(providers)
        model_list = list(models)
        self.providers = {item.provider_id: item for item in provider_list}
        self.models = {item.model_id: item for item in model_list}
        if len(self.providers) != len(provider_list):
            raise ValueError("Provider ids must be unique.")
        if len(self.models) != len(model_list):
            raise ValueError("Model ids must be unique.")
        provider_ids = set(self.providers)
        for model in model_list:
            if model.provider_id not in provider_ids:
                raise ValueError(f"Model {model.model_id} references an unknown provider.")
            if not 1 <= model.quality <= 5 or not 1 <= model.speed <= 5:
                raise ValueError(f"Model {model.model_id} quality and speed must be 1–5.")
        self.default_model_id = default_model_id or next(iter(self.models), None)
        if self.default_model_id not in self.models:
            raise ValueError("default_model_id must refer to a registered model.")

    @classmethod
    def from_file(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Model registry root must be an object.")
        raw_providers = data.get("providers", [])
        raw_models = data.get("models", [])
        if not isinstance(raw_providers, list) or not isinstance(raw_models, list):
            raise ValueError("Model registry providers and models must be arrays.")
        if any(not isinstance(item, dict) for item in raw_providers):
            raise ValueError("Each provider registry entry must be an object.")
        if any(not isinstance(item, dict) for item in raw_models):
            raise ValueError("Each model registry entry must be an object.")
        if any("id" not in item or "adapter" not in item for item in raw_providers):
            raise ValueError("Each provider registry entry requires id and adapter fields.")
        if any(
            not {"id", "provider", "model_name", "capabilities"}.issubset(item)
            for item in raw_models
        ):
            raise ValueError("Each model registry entry requires id, provider, model_name, and capabilities.")
        providers = [
            ProviderSpec(
                provider_id=item["id"],
                adapter=item["adapter"],
                enabled=item.get("enabled", False),
                local=item.get("local", False),
                base_url=item.get("base_url"),
                api_key_env=item.get("api_key_env"),
                config=item.get("configuration") or {},
                extensions=item.get("extensions") or {},
            )
            for item in raw_providers
        ]
        models = [
            ModelSpec(
                model_id=item["id"],
                provider_id=item["provider"],
                model_name=item["model_name"],
                capabilities=_string_set(item.get("capabilities", []), f"Model {item.get('id', '?')} capabilities"),
                enabled=item.get("enabled", True),
                available=item.get("available", True),
                context_limit=item.get("context_limit"),
                input_cost_per_million=item.get("input_cost_per_million"),
                output_cost_per_million=item.get("output_cost_per_million"),
                quality=int(item.get("quality", 3)),
                speed=int(item.get("speed", 3)),
                task_types=_string_set(item.get("task_types", []), f"Model {item.get('id', '?')} task_types"),
                configuration=item.get("configuration") or {},
                extensions=item.get("extensions") or {},
            )
            for item in raw_models
        ]
        default_model_id = data.get("default_model_id")
        return cls(providers, models, default_model_id)

    def validate_provider_capabilities(self, providers):
        """Fail before routing if a model overstates its adapter's support."""
        for provider_id, adapter in providers.items():
            spec = self.providers.get(provider_id)
            if spec is None:
                raise ProviderRegistrationError(
                    f"Adapter instance references unknown provider '{provider_id}'."
                )
            capabilities = getattr(adapter, "capabilities", None)
            if not isinstance(capabilities, ProviderCapabilities):
                raise ProviderRegistrationError(
                    f"Provider adapter '{spec.adapter}' must report ProviderCapabilities."
                )
            for model in self.models.values():
                if model.provider_id != provider_id:
                    continue
                unsupported = model.capabilities - capabilities.supported
                if unsupported:
                    names = ", ".join(sorted(unsupported))
                    raise ProviderRegistrationError(
                        f"Model '{model.model_id}' declares capabilities unsupported by "
                        f"adapter '{spec.adapter}': {names}."
                    )

    def get_model(self, model_id):
        if model_id in self.models:
            return self.models[model_id]
        return next((model for model in self.models.values() if model.model_name == model_id), None)

    def set_model_enabled(self, model_id, enabled):
        model = self.get_model(model_id)
        if model is None:
            raise KeyError(f"Unknown model: {model_id}")
        model.enabled = bool(enabled)

    def set_provider_enabled(self, provider_id, enabled):
        if provider_id not in self.providers:
            raise KeyError(f"Unknown provider: {provider_id}")
        self.providers[provider_id].enabled = bool(enabled)
