# AARAN Stage 5C: Windows Sandbox Verification

## Result

Codex coding execution remains disabled. This machine has no sandbox backend
that AARAN has successfully launched and independently verified. An isolated
working directory, Codex-reported writable roots, approval policy, or JSON-RPC
handshake are not proof of OS-level isolation.

## Observed environment and probes

- Codex CLI reported `codex-cli 0.174.0-alpha.17`.
- Read-only registry inspection reported `EditionID=Core` and
  `InstallationType=Client`, while `ProductName` said Windows 10 and
  `DisplayVersion` said 26H2 (build 26300). These registry labels conflict;
  this report does not treat the OS edition/version as fully verified.
- The Codex legacy Windows sandbox help exposed a restricted-token wrapper.
  Invoking its harmless help/probe path failed with
  `CreateRestrictedToken failed: 87` before a command ran.
- The documented MXC probe was run with a fresh temporary Codex home and an
  `echo` command only. First it failed because the launcher did not forward
  `SYSTEMDRIVE`. After adding that variable to its allowlist, MXC still failed
  before the command ran with
  `CreateProcessSecurityEnvironment failed (HRESULT = 0x80070002)`.
  The cause of that error was not determined. No sandboxed command execution
  or security-boundary bypass was attempted.
- AARAN passes only an allowlisted runtime environment and a fresh
  `CODEX_HOME`; API-key and other arbitrary environment variables are omitted.
  `SYSTEMDRIVE` is now forwarded because MXC requires the host value. This
  environment filtering does not itself sandbox Codex.
- Windows optional-feature inspection required elevation and was not retried.
  No Windows settings, features, firewall rules, or policies were changed.
- No authentication files or credentials were accessed. No real coding task,
  model inference, or paid request was made. Network activity was not
  monitored, so this report does not claim that the CLI made no background
  network attempts.

## Mechanism assessment

### Codex MXC

The installed CLI supports the MXC path described by the official Codex
Windows sandbox guide. The intended model is OS process containment for the
command and descendants, with workspace-specific permissions and optional
network restrictions. Codex's own App Server process is not thereby proven to
be contained. Documentation describes constraints and edge cases involving
path aliases, junctions/symlinks, hard links, temporary paths and network
shares. The actual backend failed to initialize here, therefore no file,
process, or network access restriction is verified on this computer.

**Recommendation:** MXC is the first Codex-native option to investigate again,
but keep it disabled until its backend launches and independent host-side
tests prove allowed and denied file, process and network operations. Do not
accept a protocol-reported policy as sufficient evidence.

### Legacy restricted-token sandbox

The installed CLI exposes a restricted-token mode. Its probe failed before
launch. Restricted tokens and ACL-based policies can reduce access, but an
ordinary token alone does not establish a complete filesystem boundary; token,
ACL, child-process and network behavior would all need validation. No setup or
ACL changes were made.

### Windows Sandbox

Microsoft documents Windows Sandbox as a disposable Hyper-V-isolated Windows
environment, with networking and clipboard sharing enabled by default unless
configured otherwise. Microsoft's supported-edition list excludes Windows
Home. Registry data on this machine says `Core`, usually the Home edition, but
the conflicting product/version labels and inaccessible elevated feature
inspection mean availability was not conclusively verified. Windows Sandbox
would also require an explicit, narrow folder mapping and disabled networking
and clipboard where appropriate; it is not automatically safe merely because
it is a VM. It was not enabled or launched.

### App Control / WDAC

Microsoft App Control for Business (formerly WDAC) controls which code is
allowed to run. It is valuable defense in depth but does not by itself confine
an allowed Codex process to one workspace, so it is not the required per-task
filesystem/network sandbox. No policy was inspected or changed.

### Other isolation

A dedicated, non-admin VM with a deliberately narrow project transfer channel
is a viable stronger fallback if it can be configured and tested. WSL or a
temporary directory alone is not a security boundary: host-mounted paths and
inherited access must be explicitly controlled. No additional software or VM
was installed.

## AARAN approval boundary

AARAN's `PermissionManager` bridge remains the authority for supported Codex
command, file-change, and permission-escalation approvals. Unknown or malformed
approval requests fail closed; external file changes and deletion are denied
unless the central permission layer explicitly approves them. This is an
application approval boundary, distinct from OS containment: it cannot stop a
buggy or compromised Codex process from accessing resources allowed by its
operating-system token.

The existing executor gates live work on authentication approval and
`sandbox_verified`. `sandbox_verified` must remain false until actual OS-level
checks have passed. No approval mode grants `danger-full-access`.

## Verification plan before enabling coding

On a supported and approved environment, first make the harmless MXC probe
work, then have an independent host-side harness verify that the child process
can read/write only the specifically approved paths, cannot write outside,
cannot use symlink/junction/hard-link aliases to escape, cannot access mapped
or network-share paths unexpectedly, and cannot access network except the
explicitly intended local services. Verify descendant processes inherit the
same boundary and that cancellation kills them. Test denial and unsupported
approval requests through AARAN's central PermissionManager. Only then may a
separate, explicitly approved coding task be considered.

## References

- [Codex Windows sandbox guide](https://learn.chatgpt.com/docs/windows/windows-sandbox)
- [Codex MXC sandbox implementation notes](https://github.com/openai/codex/blob/main/codex-rs/mxc-sandbox/README.md)
- [Codex App Server documentation](https://learn.chatgpt.com/docs/app-server)
- [Microsoft Windows Sandbox overview](https://learn.microsoft.com/en-us/windows/security/threat-protection/windows-sandbox/windows-sandbox-overview)
- [Microsoft App Control and AppLocker overview](https://learn.microsoft.com/en-us/windows/security/threat-protection/windows-defender-application-control/wdac-and-applocker-overview)
