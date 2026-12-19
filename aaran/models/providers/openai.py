"""OpenAI Responses API adapter (text and JSON output)."""

from aaran.models.contracts import ModelProviderError, ModelResponse, ModelUsage, ProviderCapabilities
from .base import JsonHttpTransport, ModelProvider, get_api_key, plain_messages, usage_tokens


class OpenAIProvider(ModelProvider):
    provider_id = "openai"
    capabilities = ProviderCapabilities(
        frozenset({"chat", "json_output", "planning", "coding", "reasoning", "research"}),
        {"openai": {"api": "responses", "tool_calling": False}},
    )

    def __init__(self, api_key_env="OPENAI_API_KEY", base_url="https://api.openai.com/v1", transport=None):
        self.api_key_env = api_key_env
        self.base_url = base_url.rstrip("/")
        self.transport = transport or JsonHttpTransport()

    def is_available(self, model_spec):
        return bool(get_api_key(self.api_key_env))

    def generate(self, model_spec, request):
        if request.tools:
            raise ModelProviderError(self.provider_id, "tool calling is not enabled for this adapter")
        key = get_api_key(self.api_key_env)
        if not key:
            raise ModelProviderError(self.provider_id, f"missing {self.api_key_env}")
        payload = {
            "model": model_spec.model_name,
            "input": plain_messages(request.messages),
            "max_output_tokens": request.max_output_tokens,
        }
        if request.json_mode:
            payload["text"] = {"format": {"type": "json_object"}}
        try:
            response = self.transport.post(
                self.base_url + "/responses",
                {"Authorization": f"Bearer {key}"},
                payload,
                request.timeout_seconds,
            )
        except ModelProviderError as error:
            raise ModelProviderError(self.provider_id, str(error).split(": ", 1)[-1], error.retryable, error.status_code) from None
        text = response.get("output_text")
        if text is None:
            chunks = []
            for item in response.get("output", []):
                for part in item.get("content", []):
                    if part.get("type") in {"output_text", "text"}:
                        chunks.append(part.get("text", ""))
            text = "".join(chunks)
        input_tokens, output_tokens = usage_tokens(response.get("usage"), "input_tokens", "output_tokens")
        return ModelResponse(
            str(text or ""), self.provider_id, model_spec.model_name,
            usage=ModelUsage(input_tokens, output_tokens),
        )
