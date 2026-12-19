"""Google Gemini generateContent REST adapter (text and JSON output)."""

from urllib.parse import quote

from aaran.models.contracts import ModelProviderError, ModelResponse, ModelUsage, ProviderCapabilities
from .base import JsonHttpTransport, ModelProvider, get_api_key, plain_messages


class GoogleGeminiProvider(ModelProvider):
    provider_id = "google"
    capabilities = ProviderCapabilities(
        frozenset({"chat", "json_output", "planning", "coding", "reasoning", "research"}),
        {"google": {"api": "generateContent", "tool_calling": False}},
    )

    def __init__(self, api_key_env="GEMINI_API_KEY", base_url="https://generativelanguage.googleapis.com/v1beta", transport=None):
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
        messages = plain_messages(request.messages)
        system_text = "\n\n".join(item["content"] for item in messages if item["role"] in {"system", "developer"})
        contents = [
            {"role": "model" if item["role"] == "assistant" else "user", "parts": [{"text": item["content"]}]}
            for item in messages if item["role"] not in {"system", "developer"}
        ]
        payload = {"contents": contents}
        if system_text:
            payload["systemInstruction"] = {"parts": [{"text": system_text}]}
        if request.json_mode:
            payload["generationConfig"] = {"responseMimeType": "application/json"}
        try:
            response = self.transport.post(
                self.base_url + "/models/" + quote(model_spec.model_name, safe="") + ":generateContent",
                {"x-goog-api-key": key},
                payload,
                request.timeout_seconds,
            )
        except ModelProviderError as error:
            raise ModelProviderError(self.provider_id, str(error).split(": ", 1)[-1], error.retryable, error.status_code) from None
        candidates = response.get("candidates", [])
        parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
        text = "".join(part.get("text", "") for part in parts if "text" in part)
        usage = response.get("usageMetadata", {})
        return ModelResponse(
            text, self.provider_id, model_spec.model_name,
            ModelUsage(usage.get("promptTokenCount"), usage.get("candidatesTokenCount")),
        )
