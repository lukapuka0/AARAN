"""Provider contracts, routing, privacy and usage tests with no paid calls."""

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from aaran.models.contracts import (
    ModelPermissionDenied,
    ModelProviderError,
    ModelQuotaExceeded,
    ModelRequest,
    ModelResponse,
    ModelSelectionError,
    ModelUsage,
    ProviderCapabilities,
    ProviderRegistrationError,
)
from aaran.models.providers import AnthropicProvider, GoogleGeminiProvider, OllamaProvider, OpenAIProvider
from aaran.models.factory import ProviderAdapterRegistry, build_providers
from aaran.models.registry import ModelRegistry, ModelSpec, ProviderSpec
from aaran.models.router import ModelRouter, ModelSelectionSettings
from aaran.models.usage import UsageTracker
from security import PermissionManager


class FakeTransport:
    def __init__(self, response=None, error=None):
        self.response = response or {}
        self.error = error
        self.calls = []

    def post(self, url, headers, payload, timeout):
        self.calls.append((url, headers, payload, timeout))
        if self.error:
            raise self.error
        return self.response


class FakeProvider:
    capabilities = ProviderCapabilities(frozenset({
        "chat", "tool_calling", "json_output", "planning", "coding", "reasoning", "research",
    }))

    def __init__(self, provider_id, response=None, error=None, available=True):
        self.provider_id = provider_id
        self.response = response or ModelResponse("ok", provider_id, "fake-model")
        self.error = error
        self.available = available
        self.calls = 0

    def is_available(self, model_spec):
        return self.available

    def generate(self, model_spec, request):
        self.calls += 1
        if self.error:
            raise self.error
        response = self.response
        response.model_id = model_spec.model_name
        response.provider_id = model_spec.provider_id
        return response


def model_fixture():
    providers = [
        ProviderSpec("local", "fake", True, True),
        ProviderSpec("cloud_a", "fake", True, False),
        ProviderSpec("cloud_b", "fake", True, False),
    ]
    models = [
        ModelSpec("local-small", "local", "local-small", frozenset({"chat", "tool_calling", "json_output"}), input_cost_per_million=0, output_cost_per_million=0, quality=3, speed=3),
        ModelSpec("cloud-a", "cloud_a", "cloud-a", frozenset({"chat", "json_output"}), input_cost_per_million=1, output_cost_per_million=2, quality=5, speed=5),
        ModelSpec("cloud-b", "cloud_b", "cloud-b", frozenset({"chat", "json_output"}), input_cost_per_million=0.1, output_cost_per_million=0.2, quality=4, speed=4),
    ]
    return ModelRegistry(providers, models, "local-small")


class ProviderAdapterTests(unittest.TestCase):
    def test_all_builtin_adapters_report_common_and_namespaced_capabilities(self):
        adapters = {
            "ollama": OllamaProvider(SimpleNamespace()),
            "openai": OpenAIProvider(transport=FakeTransport()),
            "anthropic": AnthropicProvider(transport=FakeTransport()),
            "google": GoogleGeminiProvider(transport=FakeTransport()),
        }
        self.assertTrue(adapters["ollama"].capabilities.supports({"chat", "json_output", "tool_calling"}))
        self.assertFalse(adapters["openai"].capabilities.supports({"tool_calling"}))
        self.assertFalse(adapters["anthropic"].capabilities.supports({"tool_calling"}))
        self.assertFalse(adapters["google"].capabilities.supports({"tool_calling"}))
        self.assertEqual(adapters["openai"].capabilities.extensions["openai"]["api"], "responses")
        self.assertEqual(adapters["anthropic"].capabilities.extensions["anthropic"]["api"], "messages")
        self.assertEqual(adapters["google"].capabilities.extensions["google"]["api"], "generateContent")
        workspace = Path(__file__).resolve().parents[1]
        registry = ModelRegistry.from_file(workspace / "config" / "model_registry.json")
        registry.validate_provider_capabilities(adapters)

    def test_openai_responses_adapter_builds_request_and_reads_usage(self):
        transport = FakeTransport({"output_text": "hello", "usage": {"input_tokens": 11, "output_tokens": 5}})
        provider = OpenAIProvider(transport=transport)
        spec = ModelSpec("oai", "openai", "gpt-test", frozenset({"chat"}))
        request = ModelRequest([{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}], json_mode=True)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-secret"}):
            response = provider.generate(spec, request)
        self.assertEqual(response.text, "hello")
        self.assertEqual((response.usage.input_tokens, response.usage.output_tokens), (11, 5))
        url, headers, payload, timeout = transport.calls[0]
        self.assertEqual(url, "https://api.openai.com/v1/responses")
        self.assertEqual(headers["Authorization"], "Bearer test-secret")
        self.assertEqual(payload["text"]["format"]["type"], "json_object")
        self.assertEqual(timeout, request.timeout_seconds)

    def test_anthropic_messages_adapter_separates_system_and_extracts_text(self):
        transport = FakeTransport({
            "content": [{"type": "text", "text": "answer"}],
            "usage": {"input_tokens": 8, "output_tokens": 4},
        })
        provider = AnthropicProvider(transport=transport)
        spec = ModelSpec("anth", "anthropic", "claude-test", frozenset({"chat"}))
        request = ModelRequest([{"role": "system", "content": "rules"}, {"role": "user", "content": "question"}])
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "anth-secret"}):
            response = provider.generate(spec, request)
        self.assertEqual(response.text, "answer")
        url, headers, payload, _ = transport.calls[0]
        self.assertTrue(url.endswith("/v1/messages"))
        self.assertEqual(headers["x-api-key"], "anth-secret")
        self.assertEqual(payload["system"], "rules")
        self.assertEqual(payload["messages"], [{"role": "user", "content": "question"}])

    def test_google_gemini_adapter_uses_generate_content_and_usage(self):
        transport = FakeTransport({
            "candidates": [{"content": {"parts": [{"text": "gemini answer"}]}}],
            "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3},
        })
        provider = GoogleGeminiProvider(transport=transport)
        spec = ModelSpec("gem", "google", "gemini-test", frozenset({"chat"}))
        request = ModelRequest([{"role": "user", "content": "question"}], json_mode=True)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "google-secret"}):
            response = provider.generate(spec, request)
        self.assertEqual(response.text, "gemini answer")
        url, headers, payload, _ = transport.calls[0]
        self.assertTrue(url.endswith("/models/gemini-test:generateContent"))
        self.assertEqual(headers["x-goog-api-key"], "google-secret")
        self.assertEqual(payload["generationConfig"]["responseMimeType"], "application/json")
        self.assertEqual(response.usage.input_tokens, 7)

    def test_cloud_adapters_require_environment_credentials_and_never_log_them(self):
        provider = OpenAIProvider(transport=FakeTransport(error=ModelProviderError("cloud", "HTTP 401", status_code=401)))
        spec = ModelSpec("oai", "openai", "gpt-test", frozenset({"chat"}))
        request = ModelRequest([{"role": "user", "content": "hi"}])
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(provider.is_available(spec))
            with self.assertRaises(ModelProviderError) as missing:
                provider.generate(spec, request)
            self.assertIn("OPENAI_API_KEY", str(missing.exception))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "never-log-this-secret"}):
            with self.assertRaises(ModelProviderError) as error:
                provider.generate(spec, request)
        self.assertNotIn("never-log-this-secret", str(error.exception))

    def test_ollama_adapter_preserves_tool_calls_and_usage(self):
        message = SimpleNamespace(
            role="assistant", content="", tool_calls=[SimpleNamespace(
                function=SimpleNamespace(name="read_file", arguments={"filename": "a.txt"})
            )],
        )
        client = SimpleNamespace(
            list=lambda: SimpleNamespace(models=[SimpleNamespace(name="qwen3.5:9b", model="qwen3.5:9b")]),
            chat=Mock(return_value=SimpleNamespace(message=message, prompt_eval_count=9, eval_count=2)),
        )
        provider = OllamaProvider(client)
        spec = ModelSpec("qwen", "ollama", "qwen3.5:9b", frozenset({"chat", "tool_calling"}))
        request = ModelRequest([{"role": "user", "content": "read a file"}], tools=[lambda: None], json_mode=True)
        self.assertTrue(provider.is_available(spec))
        response = provider.generate(spec, request)
        self.assertEqual(response.tool_calls[0].name, "read_file")
        self.assertEqual(response.tool_calls[0].arguments, {"filename": "a.txt"})
        self.assertEqual(response.raw_message, message)
        self.assertEqual(response.usage.input_tokens, 9)
        self.assertEqual(client.chat.call_args.kwargs["format"], "")
        self.assertEqual(client.chat.call_args.kwargs["tools"], request.tools)

        provider.generate(spec, ModelRequest(request.messages, json_mode=True))
        self.assertEqual(client.chat.call_args.kwargs["format"], "json")
        self.assertIsNone(client.chat.call_args.kwargs["tools"])

    def test_ollama_rejects_malformed_response_structures_without_echoing_content(self):
        from types import SimpleNamespace

        spec = ModelSpec("qwen", "ollama", "qwen3.5:9b", frozenset({"chat", "tool_calling"}))
        request = ModelRequest([{"role": "user", "content": "test"}], tools=[{"type": "function"}])
        malformed_messages = (
            SimpleNamespace(message=None),
            SimpleNamespace(message=SimpleNamespace(content={"secret": "never-print-this"}, tool_calls=[])),
            SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[
                SimpleNamespace(function=SimpleNamespace(name="write_file", arguments="never-print-this"))
            ])),
        )
        for malformed in malformed_messages:
            with self.subTest(message=malformed.message):
                provider = OllamaProvider(SimpleNamespace(chat=lambda **_kwargs: malformed))
                with self.assertRaises(ModelProviderError) as raised:
                    provider.generate(spec, request)
                self.assertNotIn("never-print-this", str(raised.exception))

    def test_ollama_accepts_documented_mapping_response_shape(self):
        spec = ModelSpec("qwen", "ollama", "qwen3.5:9b", frozenset({"chat", "tool_calling"}))
        payload = {
            "message": {
                "content": "",
                "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "readme.txt"}}}],
            },
            "prompt_eval_count": 3,
            "eval_count": 1,
        }
        provider = OllamaProvider(SimpleNamespace(chat=lambda **_kwargs: payload))

        response = provider.generate(spec, ModelRequest([{"role": "user", "content": "read"}], tools=[{}]))

        self.assertEqual(response.tool_calls[0].name, "read_file")
        self.assertEqual(response.tool_calls[0].arguments, {"path": "readme.txt"})
        self.assertEqual(response.usage.input_tokens, 3)

    def test_ollama_default_endpoint_is_explicit_loopback_and_remote_hosts_are_rejected(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from unittest.mock import Mock

        client_factory = Mock()
        fake_ollama = SimpleNamespace(Client=client_factory)
        with patch.dict(os.environ, {"OLLAMA_HOST": "https://remote.example"}), patch.dict("sys.modules", {"ollama": fake_ollama}):
            OllamaProvider()
        self.assertEqual(client_factory.call_args.kwargs["host"], "http://127.0.0.1:11434")
        with self.assertRaisesRegex(ValueError, "loopback"):
            OllamaProvider(host="https://remote.example")


class ModelRoutingTests(unittest.TestCase):
    def setUp(self):
        self.registry = model_fixture()
        self.permission_manager = PermissionManager(mode="assist")
        self.providers = {
            "local": FakeProvider("local", ModelResponse("local", "local", "local-small")),
            "cloud_a": FakeProvider("cloud_a", ModelResponse("cloud A", "cloud_a", "cloud-a")),
            "cloud_b": FakeProvider("cloud_b", ModelResponse("cloud B", "cloud_b", "cloud-b")),
        }
        self.settings = ModelSelectionSettings(local_only=False, cloud_enabled=True)
        self.router = ModelRouter(self.registry, self.providers, self.permission_manager, self.settings)

    def test_automatic_routing_uses_capabilities_quality_speed_and_cost(self):
        with patch("builtins.input", return_value="y"):
            response = self.router.complete(ModelRequest([{"role": "user", "content": "hi"}], sensitive=False))
        self.assertEqual(response.provider_id, "cloud_b")
        tool_request = ModelRequest([{"role": "user", "content": "use tool"}], required_capabilities=frozenset({"chat", "tool_calling"}), sensitive=False)
        self.assertEqual([item.model_id for item in self.router.select_candidates(tool_request)], ["local-small"])

    def test_manual_selection_and_user_override_are_honored(self):
        self.settings.selection_mode = "manual"
        self.settings.selected_model_id = "cloud-b"
        with patch("builtins.input", return_value="y"):
            selected = self.router.complete(ModelRequest([{"role": "user", "content": "hi"}], sensitive=False))
        self.assertEqual(selected.provider_id, "cloud_b")
        override = ModelRequest([{"role": "user", "content": "hi"}], model_override="cloud-a", sensitive=False)
        self.assertEqual(self.router.select_candidates(override)[0].model_id, "cloud-a")

    def test_local_only_and_enabled_flags_are_enforced(self):
        self.settings.local_only = True
        self.settings.cloud_enabled = True
        self.assertEqual([item.provider_id for item in self.router.select_candidates(ModelRequest([]))], ["local"])
        self.settings.local_only = False
        self.registry.set_model_enabled("cloud-a", False)
        self.assertNotIn("cloud-a", {item.model_id for item in self.router.select_candidates(ModelRequest([]))})
        self.registry.set_provider_enabled("cloud_b", False)
        self.assertNotIn("cloud-b", {item.model_id for item in self.router.select_candidates(ModelRequest([]))})

    def test_request_data_boundary_forces_local_routing_without_global_settings_change(self):
        self.settings.local_only = False
        self.settings.cloud_enabled = True
        request = ModelRequest(
            [{"role": "user", "content": "private local work"}],
            required_data_boundary="local",
            sensitive=True,
        )
        self.assertEqual(
            {item.provider_id for item in self.router.select_candidates(request)},
            {"local"},
        )
        self.assertFalse(self.settings.local_only)
        self.assertTrue(self.settings.cloud_enabled)

    def test_data_boundary_rejects_unknown_values_and_blocks_manual_cloud_override(self):
        with self.assertRaisesRegex(ValueError, "required_data_boundary"):
            ModelRequest([], required_data_boundary="internet")
        self.settings.selection_mode = "manual"
        self.settings.selected_model_id = "cloud-a"
        with self.assertRaises(ModelSelectionError):
            self.router.select_candidates(ModelRequest([], required_data_boundary="local"))

    def test_sensitive_cloud_send_requires_central_approval_and_falls_back_local(self):
        with patch("builtins.input", return_value="n") as prompt:
            result = self.router.complete(ModelRequest([{"role": "user", "content": "private"}], sensitive=True))
        prompt.assert_called_once()
        self.assertEqual(result.provider_id, "local")
        self.assertEqual(self.router.usage.records[0].outcome, "denied")

    def test_manual_sensitive_cloud_denial_does_not_fallback(self):
        self.settings.selection_mode = "manual"
        self.settings.selected_model_id = "cloud-a"
        with patch("builtins.input", return_value="n"):
            with self.assertRaises(ModelPermissionDenied):
                self.router.complete(ModelRequest([{"role": "user", "content": "private"}], sensitive=False))
        self.assertEqual(self.providers["local"].calls, 0)
        self.assertEqual(self.providers["cloud_a"].calls, 0)

    def test_denied_sensitive_false_cloud_request_never_reaches_provider(self):
        with patch("builtins.input", return_value="n") as prompt:
            response = self.router.complete(
                ModelRequest([{"role": "user", "content": "private payload"}], sensitive=False)
            )
        self.assertEqual(response.provider_id, "local")
        prompt.assert_called_once()
        self.assertEqual(self.providers["cloud_a"].calls, 0)
        self.assertEqual(self.providers["cloud_b"].calls, 0)
        self.assertEqual(self.providers["local"].calls, 1)

    def test_denied_cloud_request_falls_back_to_configured_local_qwen(self):
        workspace = Path(__file__).resolve().parents[1]
        registry = ModelRegistry.from_file(workspace / "config" / "model_registry.json")
        registry.set_provider_enabled("openai", True)
        qwen = registry.get_model(registry.default_model_id)
        cloud_model = registry.get_model("openai-gpt-6-2-sol")
        registry.set_model_enabled("ollama-gemma4", False)
        registry.set_model_enabled("ollama-deepseek-r1", False)
        qwen.quality, qwen.speed = 1, 1
        cloud_model.quality, cloud_model.speed = 5, 5
        local_provider = FakeProvider("ollama", ModelResponse("local qwen", "ollama", qwen.model_name))
        cloud_provider = FakeProvider("openai", ModelResponse("cloud", "openai", cloud_model.model_name))
        settings = ModelSelectionSettings(local_only=False, cloud_enabled=True)
        router = ModelRouter(
            registry,
            {"ollama": local_provider, "openai": cloud_provider},
            PermissionManager(mode="assist"),
            settings,
        )

        with patch("builtins.input", return_value="n") as prompt:
            response = router.complete(
                ModelRequest([{"role": "user", "content": "private payload"}], sensitive=False)
            )

        self.assertEqual(response.provider_id, "ollama")
        self.assertEqual(response.model_id, qwen.model_name)
        self.assertEqual(cloud_provider.calls, 0)
        self.assertEqual(local_provider.calls, 1)
        prompt.assert_called_once()

    def test_local_qwen_request_does_not_require_cloud_approval(self):
        local = FakeProvider("local", ModelResponse("local", "local", "local-small"))
        settings = ModelSelectionSettings(local_only=True, cloud_enabled=True)
        router = ModelRouter(self.registry, {"local": local}, self.permission_manager, settings)
        with patch("builtins.input") as prompt:
            response = router.complete(ModelRequest([{"role": "user", "content": "hi"}], sensitive=False))
        self.assertEqual(response.provider_id, "local")
        self.assertEqual(local.calls, 1)
        prompt.assert_not_called()

    def test_provider_failure_falls_back_and_usage_records_error_without_prompt_text(self):
        self.providers["cloud_a"].error = ModelProviderError("cloud_a", "HTTP 503", retryable=True)
        self.settings.preferred_provider = "cloud_a"
        with patch("builtins.input", return_value="y"):
            response = self.router.complete(ModelRequest([{"role": "user", "content": "private payload"}], sensitive=False))
        self.assertEqual(response.provider_id, "cloud_b")
        self.assertEqual(self.router.usage.records[0].outcome, "error")
        self.assertNotIn("private payload", str(self.router.usage.records))

    def test_usage_estimates_cost_and_quota_blocks_excess_cloud_calls(self):
        self.providers["cloud_a"].response.usage = ModelUsage(1000, 1000)
        with patch("builtins.input", return_value="y"):
            self.router.complete(ModelRequest([{"role": "user", "content": "hi"}], sensitive=True, model_override="cloud-a"))
        self.assertEqual(self.router.usage.cost_total("cloud_a"), 0.003)
        self.settings.max_session_cost_usd = 0.001
        with patch("builtins.input", return_value="y"):
            with self.assertRaises(ModelQuotaExceeded):
                self.router.complete(ModelRequest([{"role": "user", "content": "a" * 10000}], sensitive=False, model_override="cloud-a"))


class RegistryAndAgentConfigurationTests(unittest.TestCase):
    def test_registered_provider_can_be_built_without_factory_changes(self):
        registry = ModelRegistry(
            [ProviderSpec("new_local", "independent", True, True)],
            [ModelSpec("new-model", "new_local", "fake-v1", frozenset({"chat"}))],
            "new-model",
        )
        adapters = ProviderAdapterRegistry()
        adapters.register("independent", lambda spec: FakeProvider(spec.provider_id))
        built = build_providers(registry, adapter_registry=adapters)
        self.assertIn("new_local", built)
        self.assertEqual(
            ModelRouter(registry, built, PermissionManager(mode="assist")).complete(
                ModelRequest([{"role": "user", "content": "hello"}], sensitive=False)
            ).provider_id,
            "new_local",
        )

    def test_installed_entry_point_registers_provider_without_factory_changes(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        registry = ModelRegistry(
            [ProviderSpec("plugin_local", "plugin_adapter", True, True)],
            [ModelSpec("plugin-model", "plugin_local", "plugin-v1", frozenset({"chat"}))],
            "plugin-model",
        )
        entry_point = SimpleNamespace(
            name="plugin_adapter",
            load=lambda: (lambda spec: FakeProvider(spec.provider_id)),
        )
        discovered = SimpleNamespace(select=lambda **kwargs: [entry_point])
        with patch("aaran.models.factory.metadata.entry_points", return_value=discovered):
            providers = build_providers(registry, adapter_registry=ProviderAdapterRegistry())
        router = ModelRouter(registry, providers, PermissionManager(mode="assist"))
        self.assertEqual(
            router.complete(ModelRequest([{"role": "user", "content": "hello"}], sensitive=False)).provider_id,
            "plugin_local",
        )

    def test_duplicate_provider_ids_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Provider ids must be unique"):
            ModelRegistry(
                [ProviderSpec("same", "fake", True, True), ProviderSpec("same", "fake", True, True)],
                [ModelSpec("model", "same", "model", frozenset({"chat"}))],
                "model",
            )

    def test_duplicate_adapter_registration_is_rejected(self):
        adapters = ProviderAdapterRegistry()
        adapters.register("fake", lambda spec: FakeProvider(spec.provider_id))
        with self.assertRaisesRegex(ProviderRegistrationError, "already registered"):
            adapters.register("fake", lambda spec: FakeProvider(spec.provider_id))

    def test_invalid_provider_configuration_is_rejected_without_echoing_values(self):
        with self.assertRaisesRegex(ValueError, "api_key_env must be an environment variable name"):
            ProviderSpec("bad", "fake", True, False, api_key_env="not a variable or secret")

        with self.assertRaisesRegex(ValueError, "enabled/local values must be booleans"):
            ProviderSpec("bad", "fake", "false", False)

    def test_namespaced_provider_and_model_extensions_are_preserved(self):
        provider = ProviderSpec(
            "custom", "custom", True, True,
            extensions={"custom": {"region": "local"}},
        )
        model = ModelSpec(
            "custom-model", "custom", "m1", frozenset({"chat"}),
            extensions={"custom": {"reasoning_mode": "deep"}},
        )
        registry = ModelRegistry([provider], [model], "custom-model")
        self.assertEqual(registry.providers["custom"].extensions["custom"]["region"], "local")
        self.assertEqual(registry.models["custom-model"].extensions["custom"]["reasoning_mode"], "deep")

    def test_unknown_adapter_fails_clearly(self):
        registry = ModelRegistry(
            [ProviderSpec("missing", "not_installed", True, True)],
            [ModelSpec("missing-model", "missing", "v1", frozenset({"chat"}))],
            "missing-model",
        )
        with self.assertRaisesRegex(ProviderRegistrationError, "unsupported adapter"):
            build_providers(registry, adapter_registry=ProviderAdapterRegistry())

    def test_model_capabilities_must_be_supported_by_adapter(self):
        registry = ModelRegistry(
            [ProviderSpec("provider", "limited", True, True)],
            [ModelSpec("model", "provider", "v1", frozenset({"chat", "tool_calling"}))],
            "model",
        )

        class LimitedProvider(FakeProvider):
            capabilities = ProviderCapabilities(frozenset({"chat"}))

        adapters = ProviderAdapterRegistry()
        adapters.register("limited", lambda spec: LimitedProvider(spec.provider_id))
        with self.assertRaisesRegex(ProviderRegistrationError, "unsupported by adapter"):
            build_providers(registry, adapter_registry=adapters)

    def test_unsupported_request_is_rejected_before_provider_call(self):
        class ChatOnlyProvider(FakeProvider):
            capabilities = ProviderCapabilities(frozenset({"chat"}))
        provider = ChatOnlyProvider("local")
        registry = ModelRegistry(
            [ProviderSpec("local", "fake", True, True)],
            [ModelSpec("m", "local", "m", frozenset({"chat"}))],
            "m",
        )
        router = ModelRouter(registry, {"local": provider}, PermissionManager(mode="assist"))
        with self.assertRaises(ModelSelectionError):
            router.complete(
                ModelRequest([{"role": "user", "content": "use tool"}], tools=[{"name": "tool"}])
            )
        self.assertEqual(provider.calls, 0)

    def test_workspace_registry_has_local_and_disabled_cloud_providers(self):
        workspace = Path(__file__).resolve().parents[1]
        registry = ModelRegistry.from_file(workspace / "config" / "model_registry.json")
        self.assertEqual(registry.get_model(registry.default_model_id).model_name, "qwen3.5:9b")
        self.assertTrue(registry.providers["ollama"].enabled)
        self.assertFalse(registry.providers["openai"].enabled)
        self.assertIn("tool_calling", registry.get_model("ollama-qwen35-9b").capabilities)
        self.assertEqual(registry.get_model("ollama-gemma4").context_limit, 128000)
        self.assertEqual(registry.get_model("ollama-deepseek-r1").provider_id, "ollama")

    def test_agent_model_commands_support_enable_manual_override_and_auto(self):
        from agent import AARANAgent

        agent = AARANAgent()
        self.assertIn("on", agent.configure_model("model provider openai on"))
        self.assertIn("selected", agent.configure_model("model use openai-gpt-6-2-sol"))
        self.assertEqual(agent.model_settings.selection_mode, "manual")
        self.assertTrue(agent.model_settings.cloud_enabled)
        self.assertIn("off", agent.configure_model("model enable openai-gpt-6-2-sol off"))
        self.assertIn("automatic", agent.configure_model("model auto"))
        self.assertEqual(agent.model_settings.selection_mode, "automatic")


if __name__ == "__main__":
    unittest.main()
