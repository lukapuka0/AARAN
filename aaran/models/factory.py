"""Provider adapter registration, extension discovery, and construction."""

from __future__ import annotations

from importlib import metadata
import re

from .contracts import ProviderCapabilities, ProviderRegistrationError
from .providers import AnthropicProvider, GoogleGeminiProvider, OllamaProvider, OpenAIProvider


PROVIDER_ENTRY_POINT_GROUP = "aaran.model_providers"
_ADAPTER_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}$")


class ProviderAdapterRegistry:
    """Maps adapter IDs to factories without growing a factory if/else chain.

    Third-party distributions may expose a ``aaran.model_providers`` entry
    point whose name is the adapter ID and whose loaded object is a callable
    accepting one ``ProviderSpec`` and returning a provider adapter.
    """

    def __init__(self):
        self._factories = {}

    @property
    def adapter_ids(self):
        return frozenset(self._factories)

    def register(self, adapter_id, factory):
        if not isinstance(adapter_id, str) or not _ADAPTER_ID.fullmatch(adapter_id):
            raise ProviderRegistrationError("Provider adapter id must be a non-empty identifier.")
        if adapter_id in self._factories:
            raise ProviderRegistrationError(f"Provider adapter '{adapter_id}' is already registered.")
        if not callable(factory):
            raise ProviderRegistrationError(f"Provider adapter '{adapter_id}' factory must be callable.")
        self._factories[adapter_id] = factory

    def load_entry_points(self, required_adapter_ids):
        """Load only configured extension IDs; installed packages are trusted code."""
        required = set(required_adapter_ids)
        try:
            discovered = metadata.entry_points()
            if hasattr(discovered, "select"):
                points = list(discovered.select(group=PROVIDER_ENTRY_POINT_GROUP))
            else:  # pragma: no cover - compatibility with older supported Python
                points = [
                    point for point in discovered.get(PROVIDER_ENTRY_POINT_GROUP, ())
                ]
        except Exception as error:
            raise ProviderRegistrationError(
                f"Could not inspect provider extension registrations ({type(error).__name__})."
            ) from None

        matching = [point for point in points if point.name in required]
        names = [point.name for point in matching]
        if len(names) != len(set(names)):
            raise ProviderRegistrationError("Duplicate provider extension entry-point names were found.")
        for point in matching:
            if point.name in self._factories:
                raise ProviderRegistrationError(
                    f"Provider adapter '{point.name}' conflicts with an existing registration."
                )
            try:
                factory = point.load()
            except Exception as error:
                raise ProviderRegistrationError(
                    f"Provider extension '{point.name}' could not be loaded ({type(error).__name__})."
                ) from None
            self.register(point.name, factory)

    def create(self, adapter_id, provider_spec):
        factory = self._factories.get(adapter_id)
        if factory is None:
            raise ProviderRegistrationError(
                f"Provider '{provider_spec.provider_id}' references unsupported adapter '{adapter_id}'."
            )
        try:
            provider = factory(provider_spec)
        except Exception as error:
            raise ProviderRegistrationError(
                f"Provider '{provider_spec.provider_id}' adapter '{adapter_id}' could not be initialized "
                f"({type(error).__name__})."
            ) from None
        if not callable(getattr(provider, "is_available", None)):
            raise ProviderRegistrationError(
                f"Provider adapter '{adapter_id}' must implement is_available(model_spec)."
            )
        if not callable(getattr(provider, "generate", None)):
            raise ProviderRegistrationError(
                f"Provider adapter '{adapter_id}' must implement generate(model_spec, request)."
            )
        if not isinstance(getattr(provider, "capabilities", None), ProviderCapabilities):
            raise ProviderRegistrationError(
                f"Provider adapter '{adapter_id}' must report ProviderCapabilities."
            )
        return provider


def default_provider_adapter_registry():
    """Return built-ins plus configured third-party adapter registrations."""
    adapters = ProviderAdapterRegistry()
    adapters.register("ollama", lambda _spec: OllamaProvider())
    adapters.register(
        "openai",
        lambda spec: OpenAIProvider(
            api_key_env=spec.api_key_env or "OPENAI_API_KEY",
            base_url=spec.base_url or "https://api.openai.com/v1",
        ),
    )
    adapters.register(
        "anthropic",
        lambda spec: AnthropicProvider(
            api_key_env=spec.api_key_env or "ANTHROPIC_API_KEY",
            base_url=spec.base_url or "https://api.anthropic.com",
            api_version=spec.config.get("api_version", "2023-06-01"),
        ),
    )
    adapters.register(
        "google",
        lambda spec: GoogleGeminiProvider(
            api_key_env=spec.api_key_env or "GEMINI_API_KEY",
            base_url=spec.base_url or "https://generativelanguage.googleapis.com/v1beta",
        ),
    )
    return adapters


def build_providers(registry, adapter_registry=None):
    """Construct configured provider IDs using built-ins or installed plugins."""
    adapters = adapter_registry or default_provider_adapter_registry()
    adapters.load_entry_points(spec.adapter for spec in registry.providers.values())

    providers = {}
    for spec in registry.providers.values():
        providers[spec.provider_id] = adapters.create(spec.adapter, spec)
    registry.validate_provider_capabilities(providers)
    return providers
