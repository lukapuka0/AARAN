"""Ollama implementation retaining AARAN's current local tool-call path."""

import time
from ipaddress import ip_address
from urllib.parse import urlsplit

from aaran.models.contracts import (
    ModelProviderError,
    ModelResponse,
    ModelToolCall,
    ModelUsage,
    ProviderCapabilities,
)
from .base import ModelProvider


class OllamaProvider(ModelProvider):
    provider_id = "ollama"
    capabilities = ProviderCapabilities(
        frozenset({"chat", "json_output", "tool_calling", "planning", "coding", "reasoning", "research"}),
        {"ollama": {"api": "chat", "native_tool_calls": True, "json_mode": True}},
    )

    def __init__(self, client=None, host="http://127.0.0.1:11434"):
        parsed = urlsplit(host)
        hostname = parsed.hostname
        loopback = False
        if hostname:
            try:
                loopback = ip_address(hostname).is_loopback
            except ValueError:
                loopback = hostname.casefold() == "localhost"
        if (
            parsed.scheme not in {"http", "https"}
            or not hostname
            or not loopback
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Ollama local provider host must be a loopback URL without credentials or extra paths.")
        if client is None:
            import ollama
            # Pass the host explicitly so OLLAMA_HOST cannot redirect private
            # local-agent prompts to a remote service.
            client = ollama.Client(host=host, timeout=60.0)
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
            # Native tool syntax must be available on tool turns. JSON grammar
            # constrains final text and can prevent a model from emitting native calls.
            if request.tools and request.response_schema is not None:
                raise ModelProviderError(self.provider_id, "Structured schemas are not supported on tool turns.")
            response = self.client.chat(
                model=model_spec.model_name,
                messages=request.messages,
                tools=request.tools or None,
                think=False,
                format=(request.response_schema if request.response_schema is not None
                        else "json" if request.json_mode and not request.tools else ""),
                **({"options": {"num_predict": request.max_output_tokens}}
                   if request.response_schema is not None else {}),
            )
        except ModelProviderError:
            raise
        except Exception as error:
            raise ModelProviderError(self.provider_id, f"local request failed ({type(error).__name__})", retryable=True) from None
        message = _field(response, "message")
        if not isinstance(message, dict) and message is None:
            raise ModelProviderError(self.provider_id, "local response has no message object")
        # Ollama exposes reasoning separately as message.thinking. Never parse it.
        content = _field(message, "content", "")
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise ModelProviderError(self.provider_id, "local response content must be text")
        raw_calls = _field(message, "tool_calls", ()) or ()
        if not isinstance(raw_calls, (list, tuple)):
            raise ModelProviderError(self.provider_id, "local response tool calls must be a list")
        calls = []
        for call in raw_calls:
            function = _field(call, "function")
            if function is None:
                raise ModelProviderError(self.provider_id, "local response contains a tool call without a function")
            name = _field(function, "name")
            arguments = _field(function, "arguments", {})
            call_id = _field(call, "id")
            if not isinstance(name, str) or not name.strip():
                raise ModelProviderError(self.provider_id, "local response contains a tool call with an invalid name")
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                raise ModelProviderError(self.provider_id, "local response tool arguments must be an object")
            if call_id is not None and not isinstance(call_id, str):
                raise ModelProviderError(self.provider_id, "local response tool call id must be text")
            calls.append(ModelToolCall(name, arguments, call_id))
        input_tokens = _field(response, "prompt_eval_count")
        output_tokens = _field(response, "eval_count")
        for token_count in (input_tokens, output_tokens):
            if token_count is not None and (isinstance(token_count, bool) or not isinstance(token_count, int) or token_count < 0):
                raise ModelProviderError(self.provider_id, "local response token usage must be a non-negative integer")
        return ModelResponse(
            text=content,
            provider_id=self.provider_id,
            model_id=model_spec.model_name,
            usage=ModelUsage(input_tokens, output_tokens, 0.0),
            tool_calls=calls,
            raw_message=message,
            latency_seconds=time.monotonic() - started,
        )


def _field(value, name, default=None):
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)
