# Stage 5D: Universal agent adapter architecture

## Architecture

`aaran.agents` is independent of `aaran.models`. `AgentAdapterRegistry` registers,
creates, selects, and reports installed agents. It can load trusted Python
extensions from the `aaran.agents` entry-point group. Extension code executes in
the AARAN process and must be installed deliberately; the registry is not a
process or security boundary.

The adapter contract consists of `AgentTaskRequest`, `AgentProgress`,
`AgentResult`, `AgentArtifact`, and `AgentCapabilities`. Required capabilities
are task submission, progress delivery, result retrieval, and artifact retrieval.
Cancellation and resume are optional operations and unsupported calls raise
`UnsupportedAgentOperationError`. Native features remain under namespaced
extension metadata.

`CodexAgentAdapter` delegates to the existing `CodexTaskExecutor`. That executor
continues to create and persist AARAN task records, run PermissionManager checks,
use disposable workspaces, and mediate patch approvals. The adapter can accept
an AARAN-generated task ID. Codex cancellation delegates to the existing
permission-gated cancellation operation. Resume is explicitly unsupported.
Codex context and metadata mappings are also rejected until an explicit mapping
is designed. Existing authentication, sandbox, and patch workflow gates are
unchanged and remain false.

The fake adapter supports deterministic contract testing and does not make
network calls. Agent registration and selection are API-level capabilities in
this stage; the existing interactive command flow is unchanged.

## Adding an agent

An agent package implements the adapter contract and declares an entry point in
the `aaran.agents` group, with the entry-point name as its stable agent ID. The
factory receives explicitly supplied dependencies. It must report capabilities,
raise clear errors for unsupported operations, and route durable task identity,
permissions, approvals, and history through AARAN services. Model providers are
registered separately under `aaran.model_providers`.

## Limitations and next stage

- The current Codex executor is synchronous; progress is callback-based while
  submission blocks. AARAN's console cannot concurrently cancel that operation.
- Codex App Server resume is not implemented by the existing executor.
- Context and metadata are not yet mapped into Codex prompts or task records.
- Artifact retrieval exposes persisted patch summary metadata only. It does not
  expose disposable workspace files after cleanup.
- The registry does not yet wire agent selection into the user interface or
  coordinate agents. No multi-agent orchestration is included.
- Entry-point plugins are trusted in-process Python code.

The next stage should add a TaskManager-owned asynchronous dispatch service and
UI selection, while preserving one AARAN task record and PermissionManager
decisions across adapters. Multi-agent coordination should remain a later stage.
