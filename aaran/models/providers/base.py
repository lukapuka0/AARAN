"""Provider adapter contracts and safe JSON HTTP transport."""

from abc import ABC, abstractmethod
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from aaran.models.contracts import ModelProviderError, ProviderCapabilities


class ModelProvider(ABC):
    provider_id = "abstract"
    capabilities = ProviderCapabilities(frozenset())

    @abstractmethod
    def is_available(self, model_spec):
        """Return whether the model can be called without sending a prompt."""

    @abstractmethod
    def generate(self, model_spec, request):
        """Generate one provider-neutral model response."""


class JsonHttpTransport:
    """Small injectable HTTP client; never includes request headers in errors."""

    def post(self, url, headers, payload, timeout):
        request = Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            status = int(error.code)
            raise ModelProviderError(
                "cloud", f"HTTP {status}", retryable=(status == 429 or status >= 500),
                status_code=status,
            ) from None
        except (URLError, TimeoutError, OSError) as error:
            label = "request timed out" if isinstance(error, TimeoutError) else "network request failed"
            raise ModelProviderError("cloud", label, retryable=True) from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ModelProviderError("cloud", "provider returned invalid JSON") from None


def get_api_key(env_name):
    value = os.environ.get(env_name, "").strip()
    return value or None


def message_dict(message):
    if isinstance(message, dict):
        return message
    dump = getattr(message, "model_dump", None)
    if callable(dump):
        return dump(exclude_none=True)
    return {
        "role": getattr(message, "role", "user"),
        "content": getattr(message, "content", ""),
        "tool_calls": getattr(message, "tool_calls", None),
    }


def plain_messages(messages):
    output = []
    for source in messages:
        message = message_dict(source)
        role = str(message.get("role", "user"))
        if role == "tool" or message.get("tool_calls"):
            raise ModelProviderError("provider", "tool conversation is not supported by this adapter")
        content = message.get("content", "")
        if not isinstance(content, str):
            raise ModelProviderError("provider", "non-text message content is not supported by this adapter")
        output.append({"role": role, "content": content})
    return output


def usage_tokens(value, input_key, output_key):
    if not isinstance(value, dict):
        return None, None
    in_tokens = value.get(input_key)
    out_tokens = value.get(output_key)
    return (
        int(in_tokens) if isinstance(in_tokens, (int, float)) else None,
        int(out_tokens) if isinstance(out_tokens, (int, float)) else None,
    )
