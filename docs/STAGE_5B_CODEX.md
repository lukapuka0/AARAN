# Stage 5B: AARAN–Codex App Server integration

## Implemented boundary

`aaran/codex/app_server.py` is a small JSON-RPC 2.0 stdio client. It launches
`codex app-server --listen stdio://`, initializes with the App Server protocol,
tracks concurrent request IDs, dispatches server approval requests, streams
notifications, starts threads/turns, interrupts turns and closes the child
process. It does not run a sign-in flow. Error output is drained and discarded
so it cannot be copied into AARAN logs or task records.

`aaran/codex/approvals.py` maps command and file-change approval requests to
the existing `PermissionManager`. Commands must run with a current directory
inside the AARAN workspace and require the central shell approval. File changes
are classified through `authorize_path`; deletion stays subject to the
PermissionManager's always-confirm rule. Unknown and malformed requests are
denied. `PermissionManager` now recognizes `codex_task` as an execution action,
so it follows Observe/Assist/Autonomous policy instead of a parallel policy.

`aaran/codex/executor.py` creates persisted AARAN tasks, starts Codex work,
forwards progress events, supports interrupt, and stores Codex thread/turn IDs
without credentials. A completed Codex turn remains paused until a separate
verifier callback confirms it. Stage 4 task persistence and the legacy
`task_plan.json` compatibility projection remain in use.

The CLI has `codex status`, `codex task ...` and `codex cancel <task-id>`
commands. Authentication and sandbox verification are deliberately hard-off
in the AARAN application constructor. The executor refuses to submit a turn
until both explicit authorization flags are enabled. This stage did not enable
those flags.

## Security and sandbox limits

The App Server protocol approval bridge is not an operating-system sandbox.
Codex may operate within whatever Windows sandbox and configuration its own
installation actually enforces. App Server `workspace-write` by itself allows
workspace changes and does not prove Windows containment. A staging directory
does not prove containment either. Therefore no live turn was started, and
this integration stays disabled until a separate review establishes the
installed Codex/Windows restrictions and an explicit authentication method.

The process launcher uses a temporary empty `CODEX_HOME`, an isolated working
directory, and a small OS/runtime-only environment allowlist. It does not
inherit API keys or token variables and does not read the user's existing
Codex profile. Authentication-related server requests are not answered. Thread
creation additionally fails closed unless the response confirms the requested
workspace, `untrusted` approval policy, human reviewer, network-disabled
workspace-write policy, exactly the AARAN workspace as writable root, and
exclusions for temp paths. These are protocol-level checks; they do not
independently prove the Windows sandbox implementation is contained.

Task submission requires both the central `codex_task` decision and an
explicit `cloud_sensitive` PermissionManager decision because Codex inference
may disclose the task to OpenAI. App Server command/file approval callbacks
fail closed. Cancellation requires the central shell approval. The current
console task handler runs synchronously, so its cancellation API is available
to an external integration/UI but the same console prompt cannot be used while
that handler is blocked; a later asynchronous CLI/UI step is needed.

## Authentication and usage

No credentials were read and no authentication was attempted. The installed
CLI is `codex-cli 0.174.0-alpha.17`; `codex app-server --help` reports the
stdio transport and explicit startup options. Current official App Server
documentation describes ChatGPT OAuth and API-key provider paths separately.
An eligible ChatGPT account sign-in is a possible later route; API key calls
are separately billed. Account eligibility, rate limits and product access
must be checked at the time the user chooses a method. No account entitlement
or quota is assumed here.

## Verification performed

The mocked tests use simulated protocol responses and fake task clients. One
separate live check launched the installed CLI in the isolated temporary home
and completed only `initialize` / `initialized`; it observed no authentication
request. No thread, turn, model request or coding task was started. This was not
a network monitor, so the report makes no broader claim about background
network activity. The pre-change existing test baseline was 47 passing tests.

The protocol references used for this stage are the [App Server protocol and
approval documentation](https://github.com/openai/codex/blob/main/codex-rs/app-server/README.md),
the [thread-start parameters](https://github.com/openai/codex/blob/main/codex-rs/app-server-protocol/schema/typescript/v2/ThreadStartParams.ts),
and the [effective sandbox policy shape](https://github.com/openai/codex/blob/main/codex-rs/app-server-protocol/schema/typescript/v2/SandboxPolicy.ts).
