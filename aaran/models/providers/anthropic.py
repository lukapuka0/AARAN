"""Anthropic Messages API adapter (text and JSON-prompt output)."""

from aaran.models.contracts import ModelProviderError, ModelResponse, ModelUsage, ProviderCapabilities
from .base import JsonHttpTransport, ModelProvider, get_api_key, plain_messages, usage_tokens


class AnthropicProvider(ModelProvider):
    provider_id = "anthropic"
    capabilities = ProviderCapabilities(
        frozenset({"chat", "json_output", "planning", "coding", "reasoning", "research"}),
        {"anthropic": {"api": "messages", "tool_calling": False}},
    )

    def __init__(self, api_key_env="ANTHROPIC_API_KEY", base_url="https://api.anthropic.com", api_version="2023-06-01", transport=None):
        self.api_key_env = api_key_env
        self.base_url = base_url.rstrip("/")
        self.api_version = api_version
        self.transport = transport or JsonHttpTransport()

    def is_available(self, model_spec):
        return bool(get_api_key(self.api_key_env))

    def generate(self, model_spec, request):
        if request.tools:
            raise ModelProviderError(self.provider_id, "tool calling is not enabled for this adapter")
        key = get_api_key(self.api_key_env)
        if not key:
            raise ModelProviderError(self.provider_id, f"missing {self.api_key_env}")
        messages = plain_messages(request.messages)
        system = "\n\n".join(item["content"] for item in messages if item["role"] in {"system", "developer"})
        conversation = [item for item in messages if item["role"] not in {"system", "developer"}]
        payload = {
            "model": model_spec.model_name,
            "max_tokens": request.max_output_tokens,
            "messages": conversation,
        }
        if system:
            payload["system"] = system
        if request.json_mode:
            payload["system"] = (payload.get("system", "") + "\nReturn valid JSON only, with no surrounding Markdown.").strip()
        try:
            response = self.transport.post(
                self.base_url + "/v1/messages",
                {"x-api-key": key, "anthropic-version": self.api_version},
                payload,
                request.timeout_seconds,
            )
        except ModelProviderError as error:
            raise ModelProviderError(self.provider_id, str(error).split(": ", 1)[-1], error.retryable, error.status_code) from None
        text = "".join(part.get("text", "") for part in response.get("content", []) if part.get("type") == "text")
        input_tokens, output_tokens = usage_tokens(response.get("usage"), "input_tokens", "output_tokens")
        return ModelResponse(text, self.provider_id, model_spec.model_name, ModelUsage(input_tokens, output_tokens))
