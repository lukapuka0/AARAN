"""Independent capability, preference, privacy, cost and quality router."""

from dataclasses import dataclass, field

from .contracts import (
    ModelPermissionDenied,
    ModelProviderError,
    ModelQuotaExceeded,
    ModelRequest,
    ModelSelectionError,
    ModelUsage,
)
from .usage import UsageTracker


@dataclass
class ModelSelectionSettings:
    selection_mode: str = "automatic"
    selected_model_id: str | None = None
    local_only: bool = True
    cloud_enabled: bool = False
    preferred_provider: str | None = None
    specialist_preferences: dict[str, str] = field(default_factory=dict)
    max_session_cost_usd: float | None = None


class ModelRouter:
    def __init__(self, registry, providers, permission_manager, settings=None, usage_tracker=None):
        self.registry = registry
        self.providers = dict(providers)
        self.permission_manager = permission_manager
        self.settings = settings or ModelSelectionSettings()
        self.usage = usage_tracker or UsageTracker()
        self.last_route = None
        self.registry.validate_provider_capabilities(self.providers)

    def register_provider(self, provider_id, provider):
        if provider_id not in self.registry.providers:
            raise ModelSelectionError(f"Unknown provider: {provider_id}")
        previous = self.providers.get(provider_id)
        self.providers[provider_id] = provider
        try:
            self.registry.validate_provider_capabilities(self.providers)
        except Exception:
            if previous is None:
                self.providers.pop(provider_id, None)
            else:
                self.providers[provider_id] = previous
            raise

    @staticmethod
    def _required_capabilities(request):
        required = set(request.required_capabilities)
        if request.json_mode:
            required.add("json_output")
        if request.tools:
            required.add("tool_calling")
        return frozenset(required)

    def _available(self, request):
        candidates = []
        required = self._required_capabilities(request)
        for model in self.registry.models.values():
            provider_spec = self.registry.providers.get(model.provider_id)
            provider = self.providers.get(model.provider_id)
            if not model.enabled or not model.available or not provider_spec or not provider_spec.enabled or not provider:
                continue
            if request.required_data_boundary == "local" and not provider_spec.local:
                continue
            if request.required_data_boundary == "remote" and provider_spec.local:
                continue
            if not required.issubset(model.capabilities):
                continue
            provider_capabilities = getattr(provider, "capabilities", None)
            if provider_capabilities is None or not provider_capabilities.supports(required):
                continue
            if model.task_types and request.task_type not in model.task_types:
                continue
            if self.settings.local_only and not provider_spec.local:
                continue
            if not provider_spec.local and not self.settings.cloud_enabled:
                continue
            try:
                if not provider.is_available(model):
                    continue
            except Exception:
                continue
            candidates.append(model)
        return candidates

    def _score(self, model):
        quality = max(1, min(5, model.quality)) / 5
        speed = max(1, min(5, model.speed)) / 5
        if model.input_cost_per_million is None or model.output_cost_per_million is None:
            cost = 0.5
        else:
            per_million = model.input_cost_per_million + model.output_cost_per_million
            cost = 1 / (1 + per_million)
        preferred = 0.08 if model.provider_id == self.settings.preferred_provider else 0
        return quality * 0.45 + speed * 0.25 + cost * 0.30 + preferred

    def select_candidates(self, request):
        override = request.model_override
        if override is None and self.settings.selection_mode == "manual":
            override = self.settings.selected_model_id
        if override is None:
            override = self.settings.specialist_preferences.get(request.task_type)

        available = self._available(request)
        if override:
            selected = self.registry.get_model(override)
            if selected is None:
                raise ModelSelectionError(f"Unknown model override: {override}")
            if selected not in available:
                raise ModelSelectionError(f"Selected model is disabled, unavailable, disallowed, or lacks requested capabilities: {override}")
            if self.settings.selection_mode == "manual" or request.model_override:
                return [selected]
            available = [selected] + [model for model in available if model.model_id != selected.model_id]
        return sorted(available, key=self._score, reverse=True)

    def _check_quota(self, model, request):
        limit = self.settings.max_session_cost_usd
        if limit is None or self.registry.providers[model.provider_id].local:
            return
        current = self.usage.cost_total()
        content = " ".join(str(getattr(item, "content", item.get("content", "") if isinstance(item, dict) else "")) for item in request.messages)
        estimated_input_tokens = max(1, len(content) // 4)
        next_cost = model.estimate_cost(estimated_input_tokens, request.max_output_tokens)
        if current >= limit or (next_cost is not None and current + next_cost > limit):
            raise ModelQuotaExceeded(f"Configured session model-cost limit reached (${limit:.2f}).")

    def complete(self, request):
        candidates = self.select_candidates(request)
        if not candidates:
            raise ModelSelectionError("No enabled and available model satisfies this request.")
        failures = []
        sensitive_cloud_denied = False
        for model in candidates:
            provider_spec = self.registry.providers[model.provider_id]
            provider = self.providers[model.provider_id]
            # Every cloud disclosure requires explicit central approval. Do not
            # let a caller-controlled request flag bypass the permission layer.
            if not provider_spec.local:
                if sensitive_cloud_denied:
                    failures.append(f"{model.provider_id} skipped after cloud disclosure was denied")
                    continue
                self.permission_manager.mode = getattr(self.permission_manager, "mode", "assist")
                if not self.permission_manager.authorize(
                    "cloud_sensitive", target=f"{model.provider_id}/{model.model_name}", sensitive=True
                ):
                    self.usage.record(model.provider_id, model.model_name, "denied", error="sensitive cloud disclosure denied")
                    failures.append(f"{model.provider_id} disclosure denied")
                    sensitive_cloud_denied = True
                    if request.model_override or self.settings.selection_mode == "manual":
                        raise ModelPermissionDenied("Sensitive content was not approved for the selected cloud model.")
                    continue
            try:
                self._check_quota(model, request)
                response = provider.generate(model, request)
                input_tokens = response.usage.input_tokens
                output_tokens = response.usage.output_tokens
                if input_tokens is None:
                    input_text = " ".join(
                        str(getattr(item, "content", item.get("content", "") if isinstance(item, dict) else ""))
                        for item in request.messages
                    )
                    input_tokens = max(1, len(input_text) // 4)
                if output_tokens is None:
                    output_tokens = max(1, len(response.text) // 4)
                rates = model.estimate_cost(input_tokens, output_tokens)
                if response.usage.estimated_cost_usd is None:
                    response.usage.estimated_cost_usd = rates
                self.usage.record(model.provider_id, model.model_name, "success", response.usage)
                self.last_route = model.model_id
                return response
            except ModelProviderError as error:
                failures.append(str(error))
                self.usage.record(model.provider_id, model.model_name, "error", error=str(error))
                if request.model_override or self.settings.selection_mode == "manual":
                    raise
            except ModelQuotaExceeded as error:
                self.usage.record(model.provider_id, model.model_name, "quota", error=str(error))
                if request.model_override or self.settings.selection_mode == "manual":
                    raise
                failures.append("configured session model-cost limit reached")
        raise ModelProviderError("router", "all eligible providers failed: " + "; ".join(failures))
