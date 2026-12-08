# Stage 5C Stage A: Code preparation

## Implemented

- `AppServerClient` now uses the persistent `%LOCALAPPDATA%\\AARAN\\CodexHome` by default. Tests may inject an alternate home. The client never deletes the home on shutdown, and refuses a missing `LOCALAPPDATA` instead of creating an ephemeral home.
- The App Server launch explicitly requests `windows.sandbox="elevated"` and disables MXC preference. This is configuration intent only; it does not provision Windows components or prove which backend is effective.
- Codex task threads request `approvalPolicy="on-request"`, `approvalsReviewer="user"`, and `sandbox="read-only"` with network access required to be false. A writable sandbox request, mismatched effective profile, overlapping CODEX_HOME/workspace, or unexpected backend response fails closed.
- Commands still require the PermissionManager's shell approval. Proposed file changes require the complete bounded diff and a separate PermissionManager decision. Deletions use the central always-confirm delete action. Unsupported change kinds, absent/oversized diffs, unknown approval RPCs, and filesystem write-capability escalations are denied.
- Task execution and authentication remain independently gated by `sandbox_verified=False` and `authentication_approved=False` at normal construction. This stage does not change either gate or set either true.

## Secret and sandbox boundary

The client does not copy, read, log, or delete `.sandbox-secrets`; stderr is drained and discarded and credentials are excluded from the child environment allowlist. A persistent home is necessary for later sandbox setup, but it is not itself a security boundary. Stage A does not create the secrets file, configure ACLs, create Windows identities, provision Codex, authenticate, or perform a runtime probe. Protection of generated secrets still requires the separately approved Stage B provisioning and Stage C ACL/runtime verification.

The read-only profile prevents task tools from receiving broad writable workspace grants. AARAN only answers a specific file-change approval after showing its diff and obtaining a central decision. Whether the installed App Server can successfully apply an individually approved diff while running with this profile is unverified; if not, the integration must remain blocked until a safe supported bridge is established. No unrestricted direct workspace-write fallback is allowed.

## Verification gates and recovery

No configuration response, readiness result, or successful process/connection changes `sandbox_verified`. Future verification must retain both effective configuration evidence and an isolated runtime preflight, documented separately; neither this Stage A configuration nor unit tests are that proof. `authentication_approved` remains false. The existing source backups created before this stage are retained. Rollback can restore the six backed-up source/test files; the new documentation file can simply be removed. No task data or existing backups were changed.

## Stage B blockers

Stage B needs explicit administrator approval before any provisioning. It must determine supported Codex elevated setup for Windows 11 Home, provision the dedicated persistent home and required sandbox identity/configuration without granting unrestricted access, and protect generated `.sandbox-secrets` with appropriately verified Windows access controls. Stage C must gather effective configuration evidence and execute an isolated runtime preflight covering workspace access, outside-workspace denial, deletion approval, process execution, disabled network access, and attempts to bypass the approval bridge. Keep both security gates false until that evidence is reviewed. Authentication and a controlled live task remain later stages and require distinct explicit approval.
