"""Provider/model metadata registry loaded from workspace configuration."""

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any


@dataclass
class ProviderSpec:
    provider_id: str
    adapter: str
    enabled: bool
    local: bool
    base_url: str | None = None
    api_key_env: str | None = None
    config: dict[str, Any] = field(default_factory=dict)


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
        self.providers = {item.provider_id: item for item in providers}
        self.models = {item.model_id: item for item in models}
        self.default_model_id = default_model_id or next(iter(self.models), None)

    @classmethod
    def from_file(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        providers = [
            ProviderSpec(
                provider_id=item["id"],
                adapter=item["adapter"],
                enabled=bool(item.get("enabled", False)),
                local=bool(item.get("local", False)),
                base_url=item.get("base_url"),
                api_key_env=item.get("api_key_env"),
                config=dict(item.get("configuration") or {}),
            )
            for item in data.get("providers", [])
        ]
        models = [
            ModelSpec(
                model_id=item["id"],
                provider_id=item["provider"],
                model_name=item["model_name"],
                capabilities=frozenset(item.get("capabilities", [])),
                enabled=bool(item.get("enabled", True)),
                available=bool(item.get("available", True)),
                context_limit=item.get("context_limit"),
                input_cost_per_million=item.get("input_cost_per_million"),
                output_cost_per_million=item.get("output_cost_per_million"),
                quality=int(item.get("quality", 3)),
                speed=int(item.get("speed", 3)),
                task_types=frozenset(item.get("task_types", [])),
                configuration=dict(item.get("configuration") or {}),
            )
            for item in data.get("models", [])
        ]
        for model in models:
            if model.provider_id not in {provider.provider_id for provider in providers}:
                raise ValueError(f"Model {model.model_id} references an unknown provider.")
            if not 1 <= model.quality <= 5 or not 1 <= model.speed <= 5:
                raise ValueError(f"Model {model.model_id} quality and speed must be 1–5.")
        default_model_id = data.get("default_model_id")
        if default_model_id not in {model.model_id for model in models}:
            raise ValueError("default_model_id must refer to a registered model.")
        return cls(providers, models, default_model_id)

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
