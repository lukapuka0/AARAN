# Stage 4: universal model system

## Architecture

- `aaran/models/contracts.py` defines provider-neutral requests, responses,
  usage, tool-call records, and routing errors.
- `aaran/models/providers/` contains an abstract provider contract plus
  Ollama, OpenAI, Anthropic, and Google Gemini adapters.
- `ProviderCapabilities` declares the common features each adapter supports
  and carries provider-specific capability metadata in a namespace.
- `ProviderAdapterRegistry` constructs built-in adapters and discovers
  configured extension adapters through the `aaran.model_providers` Python
  entry-point group. An entry point is named with its adapter ID and loads a
  factory that accepts a `ProviderSpec` and returns a provider adapter.
- `aaran/models/registry.py` loads provider and model metadata from
  `config/model_registry.json`: provider/model enablement, local/cloud class,
  capabilities, availability, context size, task types, quality/speed scores,
  and optional USD per-million-token rates.
- `aaran/models/router.py` selects by required capabilities, task type,
  enablement/availability, privacy preferences, quality, speed, cost, and
  preferred provider. Manual selection and task-specific specialist
  preferences are supported through `ModelSelectionSettings`.
- `aaran/models/usage.py` keeps sanitized session usage, estimated spend,
  quota denials, provider errors, and privacy denials. It stores no prompts,
  credentials, or task data.
- `agent.py` routes the existing tool loop and planner through the model
  system. The legacy `main.py` chat entry point also uses the provider router.

The current score is 45% configured quality, 25% speed, 30% cost efficiency,
plus a small configured provider preference. Quality and speed are human
configuration values, not benchmark measurements. Missing cost metadata is
treated as unknown and cannot give the model the same cost advantage as a
known low rate.

## Provider extension contract

New provider packages can register an `aaran.model_providers` entry point
without adding a branch to AARAN's provider factory. Their factory receives
the configured `ProviderSpec`; adapters must implement `is_available` and
`generate`, and expose `ProviderCapabilities`. Configuration references the
adapter ID in the provider entry. Registry construction rejects duplicate
provider/model IDs, malformed provider settings, unsupported adapters, and
model capabilities that exceed the adapter declaration. Runtime routing also
checks the request (including JSON and tool requirements) before calling an
adapter.

Extension packages execute as trusted Python code inside AARAN's process and
must therefore be reviewed and installed deliberately. Provider credentials
remain referenced by environment-variable **name** in configuration; they
must not be placed in extension metadata or logs. Provider-specific metadata
belongs under a namespace, for example `extensions: {"openai": {...}}`.

## Defaults and user controls

The default configuration is local-only, automatic, and points at the
existing `qwen3.5:9b` Ollama model. Cloud providers are configured but disabled;
they require both provider enablement and a credential in the documented
environment variable. No credentials are saved to source, config, logs,
usage records, or task records.

The registry also includes Gemma 4 and DeepSeek-R1 Ollama entries as optional
local choices. They are not downloaded or installed. Ollama's live model list
is checked before routing, so either becomes eligible only after it is
available in the existing local Ollama installation.

The full CLI supports `models`, `model auto`, `model use <id>`,
`model enable <id> on|off`, `model provider <id> on|off`, `model cloud on|off`,
`model local-only on|off`, `model prefer <provider>`, `model budget <USD|off>`,
and `model usage`. These preferences are session-only; edit the registry JSON
for persistent provider/model enablement and capability or cost metadata.

Every `ModelRequest` treats content as sensitive by default. Before a cloud
provider receives a sensitive request, the router asks `PermissionManager`.
If automatic routing is denied, it skips the cloud providers for that request
and falls back to an eligible local model. A manual cloud selection that is
denied fails without silently changing the selected model.

## Provider behavior

- Ollama preserves native message/tool-call handling and reports token counts
  when available. It is the only configured provider with `tool_calling`, so
  AARAN's current workspace tools and execution/review loop remain local.
- OpenAI uses the Responses API; Anthropic uses Messages; Google uses Gemini
  `generateContent`. The three cloud adapters currently support text and JSON
  generation, not AARAN function-tool round trips. A manually selected or
  cloud-enabled general chat uses text-only requests; task planning can route
  through a model with JSON capability.
- Automatic routing tries ranked eligible models and falls back after
  provider errors/timeouts. Manual selection does not fall back, so explicit
  user overrides remain predictable.
- API calls use the Python standard library HTTP client. API keys are read at
  call time from `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, or `GEMINI_API_KEY`.
  No provider SDK or cloud credential is required for local operation.

The config's current example token rates were checked on 2026-12-08. Gemini
3.8 Flash uses its then-current introductory rates through 2026-12-31; refresh
the registry before 2027-01-01. Provider prices, model IDs, context limits,
and availability change; estimates omit caching, regional/priority tiers,
tool charges, taxes, currency conversion, and any provider-specific discounts.
The session quota blocks a request when its estimate would exceed the limit;
where token counts are unavailable it estimates tokens from text length.

## Verification and remaining work

All provider adapters are exercised with mocked responses. No OpenAI,
Anthropic, or Google API call was made and no paid request was made. The
Ollama adapter is tested both with a mock and a local service smoke request.
Cloud adapters, tool calling, real provider rate-limit behavior, actual cloud
quotas, and provider-specific billing reconciliation remain unconnected or
unverified. Usage and spend limits reset at process restart. The configured
specialist preferences are an API-level routing feature; dedicated specialist
agents have not been added. The desktop interface remains out of scope.

## API references used for adapter request shapes

- [OpenAI Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create)
- [Anthropic Messages API](https://platform.claude.com/docs/en/api/messages)
- [Gemini generateContent API](https://ai.google.dev/api/generate-content)
- [Ollama chat API](https://docs.ollama.com/api/chat)
- [Ollama Gemma 4 library entry](https://ollama.com/library/gemma4)
- [Ollama DeepSeek-R1 library entry](https://ollama.com/library/deepseek-r1)
- [OpenAI model pricing](https://developers.openai.com/api/docs/pricing)
- [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing)
- [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing)
