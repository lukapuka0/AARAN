"""Build enabled provider adapters from registry configuration."""

from .providers import AnthropicProvider, GoogleGeminiProvider, OllamaProvider, OpenAIProvider


def build_providers(registry):
    providers = {}
    for spec in registry.providers.values():
        if spec.adapter == "ollama":
            providers[spec.provider_id] = OllamaProvider()
        elif spec.adapter == "openai":
            providers[spec.provider_id] = OpenAIProvider(
                api_key_env=spec.api_key_env or "OPENAI_API_KEY",
                base_url=spec.base_url or "https://api.openai.com/v1",
            )
        elif spec.adapter == "anthropic":
            providers[spec.provider_id] = AnthropicProvider(
                api_key_env=spec.api_key_env or "ANTHROPIC_API_KEY",
                base_url=spec.base_url or "https://api.anthropic.com",
                api_version=spec.config.get("api_version", "2023-06-01"),
            )
        elif spec.adapter == "google":
            providers[spec.provider_id] = GoogleGeminiProvider(
                api_key_env=spec.api_key_env or "GEMINI_API_KEY",
                base_url=spec.base_url or "https://generativelanguage.googleapis.com/v1beta",
            )
    return providers
