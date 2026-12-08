"""Ollama implementation retaining AARAN's current local tool-call path."""

import time

from aaran.models.contracts import ModelProviderError, ModelResponse, ModelToolCall, ModelUsage
from .base import ModelProvider


class OllamaProvider(ModelProvider):
    provider_id = "ollama"

    def __init__(self, client=None):
        if client is None:
            import ollama
            client = ollama.Client(timeout=60.0)
        self.client = client

    def is_available(self, model_spec):
        try:
            result = self.client.list()
            models = getattr(result, "models", None)
            if models is None and isinstance(result, dict):
                models = result.get("models", [])
            names = {
                getattr(model, "model", None) or getattr(model, "name", None)
                or (model.get("model") or model.get("name") if isinstance(model, dict) else None)
                for model in (models or [])
            }
            return model_spec.model_name in names
        except Exception:
            return False

    def generate(self, model_spec, request):
        started = time.monotonic()
        try:
            response = self.client.chat(
                model=model_spec.model_name,
                messages=request.messages,
                tools=request.tools or None,
                think=False,
                format="json" if request.json_mode else "",
            )
        except Exception as error:
            raise ModelProviderError(self.provider_id, f"local request failed ({type(error).__name__})", retryable=True) from None
        message = getattr(response, "message", None)
        content = getattr(message, "content", None)
        if isinstance(response, dict):
            message = response.get("message", {})
            content = message.get("content", "") if isinstance(message, dict) else ""
        calls = []
        for call in (getattr(message, "tool_calls", None) or (message.get("tool_calls", []) if isinstance(message, dict) else [])):
            function = getattr(call, "function", None)
            if function is None and isinstance(call, dict):
                function = call.get("function", call)
            if function is not None:
                if isinstance(function, dict):
                    calls.append(ModelToolCall(function.get("name", ""), function.get("arguments") or {}))
                else:
                    calls.append(ModelToolCall(function.name, function.arguments or {}))
        input_tokens = getattr(response, "prompt_eval_count", None)
        output_tokens = getattr(response, "eval_count", None)
        if isinstance(response, dict):
            input_tokens = response.get("prompt_eval_count")
            output_tokens = response.get("eval_count")
        return ModelResponse(
            text=content or "",
            provider_id=self.provider_id,
            model_id=model_spec.model_name,
            usage=ModelUsage(input_tokens, output_tokens, 0.0),
            tool_calls=calls,
            raw_message=message,
            latency_seconds=time.monotonic() - started,
        )
