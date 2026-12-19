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

## Stage C implementation update (12 December 2026)

The direct-write workflow described above is superseded for task promotion by the Stage C implementation:

- `CodexTaskExecutor` creates a disposable copy below `%LOCALAPPDATA%\AARAN\CodexWorkspaces\` for each task, starts the App Server thread with that copy as its `cwd`, and cleans only that task directory after the turn. Task state is stored separately in `%LOCALAPPDATA%\AARAN\TaskState\`.
- The App Server approval bridge only accepts supported, bounded file-change requests whose paths resolve inside the task copy. It cannot approve a live-project path. App Server file-change acceptance can modify the disposable copy only.
- After completion, AARAN compares the copy to its initial snapshot and builds an immutable proposal. The host-side patch service displays exact unified before/after content and asks separately for each addition/modification and each deletion. Approval is tied to proposal ID, digest and change IDs; stale live hashes, modified proposals, unsafe paths, unsupported content and conflicts fail closed.
- AARAN creates rollback data before promotion, then performs validated file replacements/additions and deletion moves with compensating rollback on application failure. If rollback itself cannot be completed safely, recovery data is retained and the error identifies its directory. The patch service is part of the AARAN host process; it is not a separately privileged Windows service.
- Workspace copying and patch-path checks reject links/reparse points and hard-linked files. The copier excludes Git metadata and local-only state (including credentials, backups, CodexHome, `.sandbox-secrets`, task state, virtual environments and generated/cache files). Binary/invalid UTF-8 or oversized proposals are unsupported and declined.

This is application-level separation, **not verified OS isolation**. The worker and AARAN host may have permissions derived from the same interactive Windows account. The implementation does not establish that Codex's restricted child token cannot directly reach or modify the live tree; the Stage B ACL/ownership findings and runtime-token uncertainty remain blockers to enabling execution. Both gates remain false by default. No task was started and no Windows security configuration was changed for Stage C.

The patcher's transaction lock coordinates AARAN instances in-process only. It rechecks original hashes before each operation and avoids overwriting a concurrent edit during rollback, but external programs can still race between a check and an individual filesystem operation. A partially applied set is rolled back where possible; a true multi-file atomic transaction is not provided by Windows filesystems. Review recovery data and any reported incomplete rollback manually. Symlink creation was unavailable in the test account, so a mocked reparse-point test covers that rejection path; a host-level junction/symlink integration test remains outstanding.

## Stage C remediation update (13 December 2026)

This update supersedes the earlier Stage C statement that the host patch service was ready for Windows testing.

- The App Server command-approval bridge now always declines `commandExecution` requests without a prompt. Unknown approval RPCs and write-permission escalations remain denied. A separate `patch_workflow_enabled` guard defaults false and is explicitly false in `AARANAgent`, so no Codex task starts through the normal app until this guard is deliberately reviewed. This does not prove that the Codex sandbox itself prevents every command or child process from writing outside scratch; that still requires independent Windows isolation evidence.
- Approval prompts render untrusted diff/target content line by line. Control, format, surrogate and Unicode line-separator characters are escaped visibly; each original line gets a fixed prefix. Patch approvals include the exact proposal ID and digest, and apply still checks that digest, the change IDs and the before/after content hashes.
- Before saving a task record, the executor canonicalizes the task-state root, worker parent, rollback root and derived temporary root and rejects any overlap with the live tree. It also rejects nested/overlapping storage roots. The disposable copy is now written from the exact scanned snapshot bytes rather than rereading the live files after scanning.
- Workspace creation excludes named local-only directories/files and common credential/key/config/database names. A heuristic scan blocks high-confidence credential patterns and private-key/token markers; non-UTF-8 or NUL-containing files are omitted and their relative paths are recorded in task metadata. Error/report text contains file paths and scan reasons only, never matched values. This scanner is heuristic: unfamiliar encodings, secrets split across files, unknown token formats and values that do not match its patterns can be missed. Review its exclusions and scan limitations before any cloud task.
- Windows path validation rejects ADS/invalid characters, traversal, trailing dots/spaces, reserved DOS device names, non-NFC/control/format components, case-fold collisions and lexical 8.3-style `~n` names. These are supplemental checks, not final-path or file-identity proof.
- Patch transactions write rollback blobs and a journal before application, record in-flight/applied change IDs and final status, and block future applies when a prior transaction is prepared, applying, incomplete, malformed, or has an `.aaran-tmp` residue. There is no automatic recovery or cleanup; a human must compare journal before/after hashes with current files and decide each recovery action. The code will not automatically overwrite a file whose state is ambiguous.
- Patch temporary files now have unique `aaran-patch-*`/journal names and `.aaran-tmp` suffixes, are placed in per-transaction rollback storage outside the project, and are ignored by Git. No cleanup routine deletes an unrecognized residue. Same-volume storage is required.

### Windows replacement blocker and platform gate

The current patcher still uses path-based `Path` checks followed by path-based `ReplaceFileW`/rename operations. A path can change between validation and the write; therefore those checks do not close reparse-point or filesystem race windows. The service now fails closed on Windows before any live write with an explicit handle-based-backend error. The normal AARAN task workflow is also disabled by default. This is intentional; do not flip the new workflow guard or either existing security gate.

Microsoft documents `FILE_FLAG_OPEN_REPARSE_POINT` for opening a reparse point itself, `GetFinalPathNameByHandle` for obtaining a name from a handle, and `SetFileInformationByHandle` with a relative `RootDirectory` for rename operations. A production implementation must securely open and hold every path component, reject reparse points, verify final paths and stable file IDs, use handle-relative rename/create/delete, preserve intended DACL behavior for new and replaced files, and test interleaving races. These APIs were investigated but no incomplete ctypes/native substitute was added. See [CreateFileW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfilew), [GetFinalPathNameByHandle](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getfinalpathnamebyhandlew), [SetFileInformationByHandle](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-setfileinformationbyhandle), and [FILE_RENAME_INFO](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_rename_info).

### Test status and outstanding conditions

Focused command: `python -m unittest tests.test_codex_patches tests.test_codex_integration -v` — 48 tests passed, 6 skipped. The six skips are explicit: five tests that mutate temporary project files are not run on Windows because the production path-based apply backend intentionally refuses Windows writes; the actual symlink test could not create a symlink under this account. The Windows fail-closed behavior itself is tested. Mocked reparse detection, scanner behavior, path validation, sanitized prompts, overlap rejection, command denial, proposal binding, and journal blocking tests ran. These tests do not prove NTFS handle safety or actual Codex token isolation.

Before any controlled test that applies a patch, all of these are required:

1. Implement and independently review the Windows handle-based backend above, including stable file identity checks and DACL inheritance/preservation.
2. Resolve the existing Stage B SID/ownership and ACL findings; independently prove the real Codex process and descendants cannot write the live tree, rollback data or other task workspaces outside the approval service. Command approvals remain disabled unless this boundary is proven.
3. Add real Windows tests for junction/reparse swaps during apply, hard links, ADS, case/Unicode/8.3 aliases, concurrent writers, ACL outcomes, and crash injection at each journal boundary. Do not count mocks as Windows evidence.
4. Review secret-scan exclusions and limitations; scan the complete intended input set and handle each suspected credential before any content is sent to Codex.
5. Exercise on a disposable clone first; verify declined changes leave it unchanged, approved hashes match exactly, crash journals block later apply, and manual recovery preserves intervening edits.
6. Separately review the new `patch_workflow_enabled` guard and both existing security gates. Authentication remains a distinct stage. At this update, all three workflow/security controls remain false in normal AARAN construction.
