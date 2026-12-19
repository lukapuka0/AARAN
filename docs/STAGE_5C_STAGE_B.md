# AARAN Stage 5C Stage B: Elevated sandbox provisioning plan

**Status: investigation and proposal only. No setup, authentication, sandboxed command, or Windows change was performed.**

Keep AARAN's `sandbox_verified=false` and `authentication_approved=false`. Stage B provisioning by itself must not change either gate.

## Executive finding

The installed Codex CLI is `codex-cli 0.174.0-alpha.17`. Its local help confirms the elevated setup interface:

```text
codex sandbox setup --elevated --current-user --codex-home <CODEX_HOME>
```

The CLI also accepts `--user <USER>` with a required `--codex-home`. OpenAI's current Windows guide documents `codex sandbox setup --elevated --user ... --codex-home ...` from an elevated deployment process. The command is expected to request administrator approval, provision the legacy elevated sandbox, and persist `windows.sandbox = "elevated"` in that Codex home. I did not run it.

OpenAI documents Windows 11 as the recommended baseline for Codex's native Windows sandbox. Its guide does not provide an edition-by-edition matrix or explicitly certify the legacy **elevated** implementation on Windows 11 Home. The device is now independently identified as Windows 11 Home 26H2, so the generic Windows 11 recommendation applies at the OS-version level; exact Home-SKU support for CLI `0.174.0-alpha.17` remains **undocumented**, not confirmed and not explicitly excluded. Microsoft Windows Sandbox is a separate disposable VM feature and is explicitly unsupported on Windows Home; that restriction does not establish Codex elevated support either way, because Codex elevated uses local accounts, ACLs, and firewall rules rather than the Windows Sandbox feature.

## Verified facts

- Local CLI output: `codex-cli 0.174.0-alpha.17`; `codex sandbox setup --help` lists `--elevated`, `--current-user`, `--user`, and `--codex-home`. Help only was run.
- Independent OS query (`Win32_OperatingSystem`, obtained read-only with elevated query access): `Caption=Microsoft Windows 11 Home`, `Version=10.0.26300`, `BuildNumber=26300`, `OperatingSystemSKU=101`, `ProductType=1`, `OSArchitecture=64-bit`. The registry UBR is `9974`, making the full build `26300.9974`; `DisplayVersion=26H2`.
- Microsoft documents `Win32_OperatingSystem.OperatingSystemSKU` as the Windows product SKU and maps value `101` / `PRODUCT_CORE` to Windows Home. It is not a Pro SKU.
- `Get-ComputerInfo` returned `WindowsProductName=Windows 10 Home`, `WindowsEditionId=Core`, and legacy `WindowsVersion=2009`, while its `OsName`, `OsVersion`, and `OsBuildNumber` were blank in this restricted session. The registry has the same `ProductName=Windows 10 Home` label. These are legacy compatibility/registry fields and conflict with the CIM caption; CIM's OS caption/version/build plus the 26H2 display version and SKU mapping identify the installed OS as Windows 11 Home. `Version=10.0` is the Windows NT kernel version family, not the marketing release name. `systeminfo` was denied in this restricted token. DISM `/Online /Get-CurrentEdition` returned error 740 (requires an actually elevated process), so DISM confirmation was unavailable; no DISM changes were attempted.
- `%LOCALAPPDATA%\AARAN\CodexHome` did not exist at inspection time. No `.sandbox-secrets` path was found under `%LOCALAPPDATA%\AARAN`. This does not check other Codex homes or prove no credentials exist elsewhere.
- A prior Stage 5C read-only probe recorded `CreateRestrictedToken failed: 87`; another earlier MXC probe failed before a command ran. Neither proves elevated setup will work. No runtime backend is independently verified for AARAN's dedicated home.
- The current inspection process runs as `Luka_PC\CodexSandboxOffline` with a non-administrator token; this explains access-denied results from system commands. The local `Luka_PC\Luka` account is listed in the local Administrators group, but no elevated administrator token was available to this investigation.
- Existing machine-level sandbox objects are present before Stage B: enabled local accounts `CodexSandboxOffline` and `CodexSandboxOnline`, group `CodexSandboxUsers`, with both users as members. Their SIDs are contiguous under the machine SID and the group description says `Codex sandbox internal group (managed)`. These observations strongly resemble Codex-managed provisioning, but do not prove which process or Codex home created them. No matching Security event 4720 was available to establish the creator/time. Current firewall enumeration is recorded below; an earlier NetSecurity provider query returned no visible rules, but later read-only `netsh` and Windows Firewall COM enumeration found four active offline rules. Do **not** re-provision or remove these objects until the full existing state is understood. No secrets were read.
- Stage A launches App Server with `-c windows.sandbox="elevated"` and `-c features.prefer_mxc=false`; task threads request `read-only`, `approvalPolicy="on-request"`, `approvalsReviewer="user"`, and network access false. These are requested settings, not independent evidence of the active OS backend.
- Stage A executor defaults remain `sandbox_verified=False` and `authentication_approved=False`.

## Documented elevated design and expected system footprint

The following is the documented Codex design and current public source behavior, not a promise that every item is identical in CLI `0.174.0-alpha.17`. The exact helper build is bundled with the installed CLI; its implementation and every path-level change cannot be enumerated conclusively from the CLI help alone.

| Area | Expected provisioning effect | Scope / uncertainty |
|---|---|---|
| Local identities | Local users `CodexSandboxOffline` and `CodexSandboxOnline`, plus local group `CodexSandboxUsers`; sandbox users are low privilege and are not intended to be administrators. The two users are associated with the group. | Names are documented by OpenAI's engineering description and current upstream source. Check actual memberships/SIDs after setup; do not assume pre-existing objects are safe to reuse. |
| Credentials | Random account credentials are stored as DPAPI-encrypted data under `%CODEX_HOME%\.sandbox-secrets\sandbox_users.json`; sandbox users must not be able to read this directory. | File contents are secrets even though encrypted. Never print, commit, upload, or put them in ordinary backups. DPAPI portability/recovery after reinstall, profile migration, or account changes is not established here. |
| Firewall | Three outbound rules are expected for the offline identity: `codex_sandbox_offline_block_outbound`, `codex_sandbox_offline_block_loopback_tcp`, and `codex_sandbox_offline_block_loopback_udp`. The offline account is used for no-network tasks; the online account is not covered by the offline block. Some configured local proxy ports may be explicit exceptions. | Exact rule filters, profiles, proxy ports and whether setup reconciles/removes old rules depend on effective config and helper version. Inspect actual rules by name, direction, action, profile, and user SID. Do not infer "no network" from a config response. |
| ACLs | The sandbox group receives read/execute access to needed read roots; the setup/refresh process applies workspace-specific ACLs and deny-read/write controls from the effective permission profile. Codex's code explicitly treats `CODEX_HOME`, `.sandbox`, `.sandbox-bin`, and `.sandbox-secrets` as sensitive control/state areas and excludes them from sandbox capability write grants. | Paths are dynamic. Documented baseline read roots include the current user's profile and common Windows directories (`C:\Windows`, `C:\Program Files`, `C:\Program Files (x86)`, `C:\ProgramData`); applicable ACL grants can extend to these roots and the project/read roots. Exact ACEs and inheritance effects must be captured and reviewed on this machine. |
| Registry/UI | Current upstream source includes hiding sandbox accounts from the Windows sign-in screen through `HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList` values. | Confirm whether the installed helper does this and preserve pre-existing values on rollback. |
| Local security policy | OpenAI's guide says setup depends on the required sandbox-user logon rights; error 1385 indicates a logon right/policy problem. | The official guide does not enumerate the exact user-right assignments or every local policy value changed. Do not manually guess or grant broad rights. Export and compare local security policy before/after, and stop if a broader policy change is requested. |
| Codex home | Setup persists `windows.sandbox = "elevated"` in the selected `CODEX_HOME` and creates sandbox state such as `.sandbox` logs/setup marker/error state, `.sandbox-bin` helper files, and `.sandbox-secrets`. | Stage A's intended location is `%LOCALAPPDATA%\AARAN\CodexHome`. Protect its parent and files. Setup/refresh may add read ACLs to helper/read roots. |
| Account profiles | Windows may create profile-related state for sandbox accounts during use. | Whether and when both profiles materialize is not guaranteed by the public guide and has varied in reports. Inspect `C:\Users`/`Win32_UserProfile` after setup; never force a first logon as a workaround without separate review. |

The active Local Policies are therefore **not fully enumerated** by public documentation. The plan is to capture relevant security policy before/after and compare; it is not safe to claim that no local policy or ACL outside CodexHome changes. OpenAI also reports the setup may fail when local-account/group creation, firewall changes, or needed logon rights are blocked.

## Windows 11 Home assessment

**Documented:** OpenAI's native Windows guide recommends Windows 11 generally and says `elevated` requires administrator-approved setup. It lists account/group creation, firewall changes, and sandbox-user logon rights as setup dependencies. It does not name a Home/Pro SKU restriction or explicitly certify SKU 101. Microsoft maps SKU 101 to Windows Home and separately excludes Home from the Windows Sandbox VM feature.

**Assumption / unverified:** The generic Windows 11 recommendation likely includes Windows 11 Home for the Codex native sandbox, but there is no edition-specific assurance for elevated setup on CLI `0.174.0-alpha.17`. A successful setup on another Home machine or a public issue report would not be an official guarantee. Treat exact Home-SKU compatibility as **unconfirmed** and keep the blocker open pending an explicit OpenAI support statement or a separately approved, controlled compatibility evaluation.

The prior apparent Windows 10/11 mismatch is resolved: this host reports Windows 11 Home, 26H2, build 26300.9974, SKU 101 through CIM; the stale `ProductName` registry/`Get-ComputerInfo` label says Windows 10 Home, while `EditionID=Core` still correctly indicates Home. The value `2009` from `Get-ComputerInfo.WindowsVersion` is not the marketing release. DISM could not be queried without a genuinely elevated process. Do not use the stale ProductName as evidence of Windows 10.

## Prerequisite check (read-only)

- Codex CLI `0.174.0-alpha.17` is installed, and its local setup help confirms the `--elevated`, `--current-user`, and `--codex-home` options.
- WinGet resolves on PATH, but running `winget --version` was denied by the restricted sandbox token. Availability to the normal interactive user remains unverified. The Codex guide says WinGet should be available; no installation was attempted.
- Windows Defender Firewall service `MpsSvc` is running. The initial NetSecurity provider query could not enumerate rules under this token; subsequent read-only `netsh` and Windows Firewall COM enumeration found four enabled rules scoped to the offline sandbox account. See the existing-machine-state findings below for their names and limits.
- The interactive account `Luka_PC\Luka` is a member of local Administrators, but the current token is non-admin and running as the sandbox offline account. An actually elevated setup process/UAC approval will be required. Whether UAC can be approved and whether local account/group creation, firewall writes, and required logon rights are permitted remains untested.
- The Codex sandbox users/group already exist, so local account/group creation is not currently missing, but their prior provenance/state is unknown. This is a blocker to blindly re-running setup.
- `C:\Users\rodin\AppData\Local\AARAN\CodexHome` and its `.sandbox-secrets` path are absent. No other Codex home or secret contents were inspected.
- Windows Sandbox and Hyper-V are not prerequisites for Codex's legacy elevated backend; that backend is a separate local-account/ACL/firewall mechanism. Windows Sandbox being unsupported on Home is not the missing prerequisite here.

## Existing machine state investigation (read-only, 12 December 2026)

No setup or readiness operation was run. The queries below used the current non-administrator `Luka_PC\CodexSandboxOffline` token; no elevation was requested.

### Local accounts and group

| Object | SID | Observed state |
|---|---|---|
| `CodexSandboxUsers` | `S-1-5-21-2897923487-2825425353-99218681-1004` | Present. Description: `Codex sandbox internal group (managed)`. |
| `CodexSandboxOffline` | `S-1-5-21-2897923487-2825425353-99218681-1005` | Present, enabled, local source, member of `CodexSandboxUsers`; blank account description. Current inspection process runs under this identity. |
| `CodexSandboxOnline` | `S-1-5-21-2897923487-2825425353-99218681-1006` | Present, enabled, local source, member of `CodexSandboxUsers`; blank account description. |

Both accounts showed `PasswordRequired=True`, `UserMayChangePassword=True`, and the same `PasswordLastSet` value in LocalAccounts. The account query does not expose an account-created timestamp. A read-only Security event-log search returned no matching account-creation event 4720, so creator and creation time remain unknown. The names, group description, matching firewall SIDs and consecutive RIDs are strong Codex fingerprints, but **Codex authorship is inferred, not proven**. The prior single-user-context dates are not evidence of when AARAN's home was provisioned.

### Firewall rules

The NetSecurity PowerShell provider failed with `CimException` under this token. Read-only `netsh advfirewall` plus the Windows Firewall COM policy API succeeded. COM enumerated 525 firewall rules and found only the four listed below matching Codex/sandbox names or the offline/online/group SIDs; no differently named user-scoped sandbox rules were found. All four are enabled and scoped by `LocalUserAuthorizedList` to the `CodexSandboxOffline` SID only. All apply to Domain, Private, and Public profiles.

| Rule | Direction | Action | Network filter | State |
|---|---|---|---|---|
| `codex_sandbox_offline_block_inbound` | Inbound | Block | Non-loopback IPv4/IPv6 | Enabled |
| `codex_sandbox_offline_block_outbound` | Outbound | Block | Non-loopback IPv4/IPv6 | Enabled |
| `codex_sandbox_offline_block_loopback_tcp` | Outbound | Block | TCP loopback, all ports (except any separate proxy allow rule) | Enabled |
| `codex_sandbox_offline_block_loopback_udp` | Outbound | Block | UDP loopback | Enabled |

The first three outbound rules from the previous Stage B expected-state list are present. The inbound rule is an additional active rule not listed in that earlier summary. No rules were changed. Firewall policy-store precedence and policy provenance were not modified or independently established.

### Registry and filesystem ACLs

- `HKLM\...\Winlogon\SpecialAccounts\UserList` has DWORD values `CodexSandboxOffline=0` and `CodexSandboxOnline=0`, consistent with the documented hide-from-sign-in-screen behavior.
- `%LOCALAPPDATA%\AARAN` does not exist. Therefore `%LOCALAPPDATA%\AARAN\CodexHome` and its `.sandbox-secrets` directory/file are absent. No secret contents were read.
- Reading the DACL on `C:\Users\rodin` was denied. On `C:\Users\rodin\AppData\Local`, the owner is `Luka_PC\Luka`; direct allow ACEs grant `ReadAttributes` to each sandbox user and an inherited allow ACE grants `CodexSandboxUsers` `ReadAndExecute, Synchronize`.
- On the AARAN repository root, an explicit allow ACE grants `CodexSandboxUsers` `Modify, Synchronize`. On `.git`, the owner is `Luka_PC\CodexSandboxOffline` and the group Modify ACE is inherited. These permissions exist independently of Stage A's per-thread `read-only` request; their provenance and effective interaction with that sandbox policy have not been established. Treat this as a material mismatch to investigate before any AARAN task is enabled.
- These are targeted observations, not a recursive inventory of the entire user profile or every filesystem path. Profile-root ACL access was denied; no ACL was changed.

### Codex setup/readiness status

The supported redacted `codex doctor --json` diagnostic was run without starting sign-in or an App Server. Its default Codex home is the existing `%USERPROFILE%\.codex` context because `CODEX_HOME` was unset; this is **not** AARAN's dedicated home. The reported sandbox fields were `sandbox.helpers=status ok` / `sandbox configuration is readable`, filesystem and network sandbox settings `restricted`, approval policy `OnRequest`, and `sandbox backend=disabled`. The overall doctor process exited 1 due to other checks; their details were not included here. These are configuration diagnostics, not proof of active process containment or the readiness of the absent AARAN home.

The documented `windowsSandbox/readiness` RPC was not called: AARAN's App Server is not running for its dedicated home, and starting it through Stage A would create that home, which would violate this read-only investigation. There is no AARAN-specific setup marker, sandbox log, or readiness response to inspect. Do not infer AARAN elevated readiness from the machine-level accounts or firewall rules.

### Comparison and disposition

| Expected | Observed | Assessment |
|---|---|---|
| Two low-privilege Codex users and a managed group | Both users and group exist; members match | Present; provenance and creation time unknown. |
| DPAPI credential file in AARAN `CODEX_HOME\.sandbox-secrets` | AARAN CodexHome does not exist | Missing for AARAN. Do not inspect another home's secret store or assume it is portable. |
| Offline firewall egress and loopback restrictions | Four enabled rules, scoped to offline user SID | Present and stronger than the three-outbound-rule summary; inbound rule is extra. |
| Sandbox filesystem ACLs | AppData Local has read ACEs; repository root has explicit group Modify and `.git` is owned by Offline | Potentially conflicting with AARAN's read-only task intent; origin and effective enforcement unverified. Profile root inspection was denied. |
| AARAN home configured for elevated backend and setup readiness | Home absent; default-home doctor reports backend disabled; no AARAN readiness query | Not established for AARAN. |

**Conclusion:** the machine has substantial, likely Codex-related machine-wide provisioning, but it is not an AARAN-home-ready state. Account creator/provenance, profile-wide ACL scope, Windows policy provenance, and the effective read-only boundary remain unknown. Keep both AARAN gates false. Do not run setup or uninstall against these machine-global objects until an administrator-reviewed baseline identifies the home and state that own them.

## Project ACL and sandbox permission audit (read-only, 12 December 2026)

This recursive DACL inspection used the current non-administrator `CodexSandboxOffline` token. It queried the repository root and all descendants (298 file/directory objects); no ACL query errors were returned. No write probe was performed, since that would alter project state. The findings describe the access control lists, not a live process token access check.

### Group membership and project ACL

- `CodexSandboxUsers` contains exactly two local members from `Get-LocalGroupMember`: `Luka_PC\CodexSandboxOffline` (enabled, SID ending `-1005`) and `Luka_PC\CodexSandboxOnline` (enabled, SID ending `-1006`). The current inspection process token includes the group SID. No other direct members were returned.
- The project root has an **explicit, inheritable Allow Modify, Synchronize** ACE for `CodexSandboxUsers` (`ContainerInherit,ObjectInherit`). This is not inherited from a parent; it originates on the project root and propagates down the tree.
- Across the 298-object scan, descendants inherit the root group ACE. `.git` additionally has explicit Deny entries for two different, unresolved SIDs (`S-1-5-21-3787701353-3763452767-97958506-2044859627` and `S-1-5-21-761225134-1913169913-104346407-1028894497`). Those entries do not name `CodexSandboxUsers` or the two sandbox account SIDs and do not cancel the inherited group Modify allow. The same two unresolved SIDs also have explicit Modify allows at the project root. Their identity and purpose need administrator review before any ACL remediation.
- The current DACL owner is the real user at the project root, but `CodexSandboxOffline` owns 155 scanned objects, including `.git` and project files. Ownership has special Windows security implications (including the ability to manage the DACL); the exact effective access for a restricted child token was not tested.

Accordingly, at the ordinary Windows DACL layer, **both sandbox accounts are authorized for Modify on the AARAN project tree by group membership**. This includes creating, changing, and deleting project files. No applicable deny ACE for the sandbox group or either sandbox user was found in this project scan. Do not treat the `.git` denies for the unresolved SIDs as protection for the sandbox accounts.

### Does this bypass individual diff approval?

The ACL is not an individual-diff approval control. Any process running with an unrestricted token for either group member would have DACL authorization to write project content directly, outside AARAN's approved-diff handler. Codex's elevated backend is documented to run commands under a restricted token and uses permission-derived write capabilities/ACL controls; those may independently prevent a task process from writing in read-only mode. The current ACL alone therefore establishes a serious, concrete write authorization, but **does not prove** that the correctly launched, restricted Codex child can write or bypass the Stage A approval flow. No task or write test was run, and the active AARAN backend is not verified. Treat the individual-diff workflow as unprotected until an external, non-mutating verification demonstrates that arbitrary task writes are denied and only the host-side approved-diff path can alter files.

This reinforces the Stage A compatibility issue: a read-only task thread does not itself make an OS-level approved file-diff exception safe. AARAN must not set either gate true or launch tasks while this mismatch and runtime behavior remain unresolved.

### Firewall scope (rechecked)

Windows Firewall COM returned the same four enabled rules. `Profiles=2147483647` indicates all profiles; each rule's `LocalUserAuthorizedList` is restricted to the offline account SID ending `-1005`, not the group or Online account.

| Rule | Direction / action | Protocol and address/port scope | Enabled |
|---|---|---|---|
| `codex_sandbox_offline_block_inbound` | Inbound / Block | Any protocol; all local ports; remote non-loopback IPv4 and IPv6 ranges; any local address | Yes |
| `codex_sandbox_offline_block_outbound` | Outbound / Block | Any protocol; all local ports; remote non-loopback IPv4 and IPv6 ranges; any local address | Yes |
| `codex_sandbox_offline_block_loopback_tcp` | Outbound / Block | TCP; any local port/address; remote `127.0.0.0/8` and `::/127`; remote ports 1–65535 | Yes |
| `codex_sandbox_offline_block_loopback_udp` | Outbound / Block | UDP; any local port/address; remote `127.0.0.0/8` and `::/127`; any remote port | Yes |

The TCP rule description says “Except Proxy”; the inspected rule itself blocks the listed loopback range and ports. Any separate proxy allow rule and effective precedence are not established here. These firewall rules constrain network access for Offline; they do not grant or remove filesystem access, and they do not constrain Online through their user SID scope.

### Comparison with documented Codex behavior and setup impact

OpenAI's engineering explanation describes elevated commands as running as one of these separate sandbox principals, with filesystem permissions and restricted tokens, and describes granting read access to required roots. Current public upstream setup source has explicit read-root ACL grants and protected Codex-home/secrets ACL operations. Its setup logic also consumes permission-derived write roots/capabilities. That source is upstream `main`, not the exact installed CLI `0.174.0-alpha.17` helper, so it cannot establish the exact mutation this machine would receive.

For this machine, the sandbox principals already have inherited project Modify rights and Offline is owner of many objects. **Whether setup would leave those entries, refresh/add entries, or apply a restrictive deny/capability policy across this existing tree is unverified for the installed helper and its effective Stage A profile.** The previous setup plan is not a promise that setup removes pre-existing broad ACEs. Do not run setup expecting it to repair the project ACL. Setup may also add read ACLs to other roots and write ACLs for configured write roots; source behavior and path coverage vary by version/profile. A run could expand or otherwise alter ACL state; preserve a baseline and require a reviewed before/after diff before any future setup.

### Recommended remediation for human review (not applied)

1. Keep both AARAN gates false and do not launch a coding task or sandbox setup.
2. Have an administrator identify the two unresolved SIDs and the history/intent of all sandbox ownership and ACEs. Capture owner, DACL, inheritance, and effective access across the full project, including reparse points and the `.git` tree, before changing anything.
3. For the intended read-only task model, the target project DACL should grant sandbox identities/group only the minimum read/execute access required and should not make sandbox identities owners or grant them `Modify`, write, delete, or `WRITE_DAC` access. Preserve real-user, SYSTEM, and Administrators management rights. Do not apply a broad recursive reset or blindly remove unresolved ACEs.
4. Preserve individual diff approval through a host-controlled apply path: task processes remain unable to write the project; AARAN validates and presents a diff; only after approval does a separately constrained host-side component apply that specific diff. Confirm this model in a disposable clone before enabling AARAN. If Codex's approved-diff operation requires the sandbox process itself to write, stop and redesign the boundary rather than granting general project Modify rights.
5. After a human-approved remediation, re-enumerate effective token/DACL behavior and verify direct writes are denied without changing the real project. Then separately review the exact installed-helper ACL plan before provisioning.

No accounts, ACLs, firewall rules, policies, or project files were changed during this audit.

## Protection plan

### `%LOCALAPPDATA%\AARAN\CodexHome`

- Use this dedicated home only for AARAN's App Server. Keep it separate from the repository/workspace; Stage A already rejects overlap.
- Before provisioning, capture the existing path state and ACLs; inspection found the directory absent at this audit. Let Codex create its required layout rather than hand-creating sandbox control files.
- Keep the real Windows user, SYSTEM, and Administrators able to manage the home. Grant the sandbox principals only the access the Codex setup requires. Review the resulting DACL and inheritance on the parent, `config.toml`, `.sandbox`, `.sandbox-bin`, and `.sandbox-secrets`.
- Ensure sandbox principals cannot modify `config.toml`, helper executables, marker/log state, or secrets. A detected unexpected broad ACE, owner change, unresolved SID, loss of user/SYSTEM/Admin access, or project ACL error is a stop condition.
- Keep this directory out of Git, cloud sync, and unencrypted backups. The project `.gitignore` already excludes `CodexHome` and `.sandbox-secrets`, but filesystem placement outside the repository is the primary boundary.

### `.sandbox-secrets`

- Treat the whole directory and `sandbox_users.json` as sensitive local credentials. Do not inspect or print file contents.
- Require an ACL that permits only the interactive owner and Windows servicing principals (SYSTEM/Administrators as needed) to manage/read it; the Codex sandbox accounts/group must have no read/write access. Verify using `icacls` and effective access, not just expected names.
- Preserve DPAPI-protected data only in a protected same-machine recovery plan. Do not copy it to the second PC or assume DPAPI blobs can be restored there.
- Never delete this directory as a routine cleanup: Codex may need the stored credentials to start sandbox identities, and deletion can cause re-provisioning. During rollback follow the installed CLI's uninstall flow and retain the home until the account/rule state is understood.

## Selecting elevated and failing closed

Stage A's explicit CLI config override is useful but only selects a requested implementation. `features.prefer_mxc=false` is not an admin-enforced guarantee against later config changes, and a config echo/readiness response does not prove runtime identity. OpenAI documents `requirements.toml` as the admin-enforced policy layer:

```toml
allowed_sandbox_modes = ["read-only"]
allowed_approval_policies = ["on-request"]

[allowed_permission_profiles]
":read-only" = true

[windows]
allowed_sandbox_implementations = ["elevated"]
allow_mxc = false
```

The Windows section is documented for `%ProgramData%\OpenAI\Codex\requirements.toml`. `allowed_sandbox_implementations = ["elevated"]` prevents `unelevated` as a legacy fallback; it does not by itself block MXC. `allow_mxc = false` is the separate managed requirement that blocks both automatic and explicit MXC. Restricting legacy modes/permission profiles to read-only prevents opting into full-access modes through those supported Codex surfaces. This managed policy is machine-wide and may affect other Codex users; review for existing requirements before merging. A local administrator can change machine policy, so AARAN's own gates must still fail closed.

Also set the AARAN Codex home to `windows.sandbox = "elevated"`. Stage A already passes the elevated override and disables MXC preference at startup; retain both. If Codex reports setup failure, an unknown backend, a policy mismatch, or cannot enforce the requested profile, AARAN must stop rather than retry in `unelevated`, MXC, or full access.

## Independent active-backend verification (Stage C prerequisite)

The following are configuration/health evidence only, not proof: `windows.sandbox` in config, App Server `windowsSandbox/readiness`, successful `windowsSandbox/setupCompleted`, a setup marker, or the thread/start response saying `readOnly` and `networkAccess=false`.

Before setting `sandbox_verified=true`, a separately reviewed Stage C harness must:

1. Record the effective managed requirements and thread policy, then observe the actual spawned command process from outside the sandbox. Inspect its Windows token owner SID and restricted SIDs; compare them to the actual `CodexSandboxOffline`/`CodexSandboxOnline` account SID and runner process chain. For Stage A's network-disabled task profile, expect the offline principal. Do not trust a child-reported `whoami` result by itself.
2. Independently inspect effective firewall rules and their user-SID scoping. Perform controlled allowed/denied filesystem checks for workspace reads, workspace writes (must remain denied in read-only mode), outside-workspace access, CodexHome/secrets access, and path alias/junction/hard-link cases.
3. Verify outbound network and loopback behavior from a disposable test workspace, plus process descendants and cancellation. Use host-observed results and Codex sandbox logs as supporting evidence; logs/config alone are insufficient.
4. Preserve redacted evidence and verify failures/unknown modes block execution. Do not authenticate or start a real coding task until a separate explicit approval after Stage C review.

## Stage A compatibility and unresolved workflow issue

Read-only task threads deliberately have no writable roots. An approved file diff request through AARAN's central handler does not necessarily grant the App Server process an OS-level write exception, and may conflict with the read-only Windows filesystem boundary. Stage A itself says this behavior is unverified. **Do not widen the sandbox or add an unrestricted write fallback to make diffs apply.** In Stage C, test a synthetic diff in a disposable clone and establish whether the Codex server can apply an individually approved diff safely under the read-only profile. If it cannot, keep task execution disabled and redesign a narrow host-mediated apply path or a separately approved permission workflow.

Also, local policy requirements or the selected backend may be constrained by another Codex install/configuration layer. Inspect effective config and requirements. Do not treat `approvalsReviewer="user"` as operating-system containment.

## Rollback and recovery plan

- Before any future provisioning, record CLI version/path; Windows edition/build; existing local users/groups with SIDs/memberships; firewall rules; relevant registry values; security policy export; and ACL/security descriptors for CodexHome, the user's profile and each project/read root. Store these records locally with restrictive ACLs. Because the exact ACL footprint is dynamic and can be large, do not use blanket `icacls /reset` or recursive take-ownership as a rollback.
- If setup fails or partially completes, keep both AARAN gates false, do not launch a task, retain the Codex sandbox logs/setup error report, and inspect the actual users, group, firewall, registry, policy and ACL changes against the baseline.
- The installed CLI help identifies `codex sandbox uninstall`; current Codex CLI documentation says to stop apps using the sandbox and the provisioning service first, then run it elevated. It removes machine-wide sandbox accounts and network rules but **keeps the Codex home, sandbox directories, and filesystem permissions**. Therefore it is not a full ACL rollback. Restore only reviewed differences from the captured baseline; do not remove unrelated user ACLs or broad-reset the profile.
- Restore the prior managed `requirements.toml` contents/config only after confirming no other Codex deployment relies on the restrictions. Preserve sandbox secrets until uninstall and account state are confirmed; do not copy DPAPI data to another machine. If setup changed profile ACLs unexpectedly or ownership is lost, stop and use Windows recovery/support rather than applying broad repair commands.

## Proposed commands (not executed)

These are the anticipated commands after the edition/support review and a separate approval for Windows changes. They are **not** a safe-to-run instruction until baseline capture, managed-policy merge review, and approval are complete.

```powershell
# Confirm the OS again immediately before any change.
winver
Get-ComputerInfo | Select-Object WindowsProductName, WindowsEditionId, WindowsVersion, OsBuildNumber

# Set the dedicated Codex home for this PowerShell session.
$env:CODEX_HOME = Join-Path $env:LOCALAPPDATA 'AARAN\CodexHome'

# Admin-enforced policy file location (merge the TOML above with any existing
# requirements.toml; do not overwrite existing policy without reviewing it).
$requirements = Join-Path $env:ProgramData 'OpenAI\Codex\requirements.toml'
New-Item -ItemType Directory -Force (Split-Path $requirements) | Out-Null
notepad $requirements

# Provision the current Windows user. Codex should present its approved
# elevation flow; review the UAC publisher/target before consenting.
codex sandbox setup --elevated --current-user --codex-home $env:CODEX_HOME

# Later rollback only, after stopping Codex apps and the provisioning service:
codex sandbox uninstall
```

The setup command itself saves `windows.sandbox = "elevated"` for that Codex home according to OpenAI's documentation. Do not hand-edit sandbox markers or `.sandbox-secrets`. The rollback command above is only for a separately approved rollback; it does not restore ACLs.

## Stage 5C architecture reassessment and decision (read-only, 12 December 2026)

This section supersedes any implication above that direct live-workspace use should follow merely after running elevated setup. No setup, App Server startup, sign-in, task, write test, ACL change, or application-code change was performed for this reassessment. The installed CLI is `codex-cli 0.174.0-alpha.17`.

### Verified Stage A file and approval flow

- `CodexTaskExecutor.submit_task` checks both gates, task approval, and cloud disclosure approval before starting anything. It attaches `PermissionManagerBridge`, starts App Server, starts the thread at `self.workspace`, and requests `sandbox="read-only"`, `approval_policy="on-request"`. Normal construction sets both gates false.
- `AppServerClient.start` launches `codex app-server --listen stdio://` with `-c windows.sandbox="elevated"` and `-c features.prefer_mxc=false`. It creates the persistent CodexHome directory first. These flags express intent; they do not prove setup, runtime backend, or effective process isolation. App Server initialization can return server metadata, but it is not a sandbox verification.
- `AppServerClient.start_thread` refuses non-read-only requests and validates the returned cwd, approval policy/reviewer, `readOnly` sandbox type, and network false. These are App Server response checks and not independent Windows token/ACL checks.
- `PermissionManagerBridge` receives a `fileChange` item's path/kind/diff, asks PermissionManager to approve that individual diff (deletions use the delete action), then returns `accept` to App Server. **AARAN does not apply the diff itself.** Acceptance lets Codex/App Server complete the file change in the thread workspace. This is why diff application under the read-only profile remains unverified.
- `PermissionManagerBridge._file_changes` resolves paths but currently does not require the resolved target to be under its configured workspace. A path outside the workspace can reach the approval prompt, subject to the PermissionManager decision. This must be fixed before production: fail closed on absolute/out-of-root paths, reparse points, aliases, and unsupported path forms, with the displayed target bound to the exact approved diff.
- The legacy `Agent.run_python` and `launch_python` run host Python subprocesses under the current Windows user, not under the Codex sandbox. They check that the script itself is in the workspace, but arbitrary code in that script can perform other filesystem operations available to the user. The plan-level approval in `execute_plan` covers multiple task steps and task-related Python execution; it is not a per-file OS boundary. Disable or separately constrain these paths for the Codex workflow until they have equivalent isolation.

### SID and ownership findings: established versus unresolved

- The two unresolvable SIDs are `S-1-5-21-3787701353-3763452767-97958506-2044859627` and `S-1-5-21-761225134-1913169913-104346407-1028894497`. Windows could not translate them to local account names; neither has a matching local user/group, `Win32_UserProfile`, or `ProfileList` entry. Their source, former principal names, and intended purpose are **unknown**. Their different machine SID prefix is evidence they do not belong to the current local machine account SID namespace, but is not proof of which other machine/domain they came from.
- The first SID and second SID each have an explicit Modify ACE at the AARAN root. `.git` has explicit Deny ACEs for both; these are not sandbox-account denies. The sandbox group Modify allow is still inherited there.
- A recursive owner scan reconfirmed 155 objects owned by `CodexSandboxOffline`: 26 under `.git`, 55 under `aaran`, 40 under `backups`, 2 under `config`, 9 under `docs`, 14 under `tests`, and 9 root/cache items. Their last-write dates cluster on 8–9 December 2026. This broad pattern is consistent with objects created or re-owned while work ran as Offline, but Windows owner metadata does not record the creator or explain how/when ownership changed. **The cause cannot be established from the available read-only metadata.**
- The Windows DACL grants Offline and Online Modify through their enabled membership in `CodexSandboxUsers`. Thus the ordinary DACL layer authorizes both to write/delete project files; Offline ownership also gives special DACL-management capability on its owned objects. No filesystem write or access-check probe under an Online logon was performed. The process-level behavior of Codex's restricted token, including its restricting SIDs and any setup-applied deny/write-capability ACEs, remains unverified. Do not report that either token can or cannot successfully write in the actual sandbox until a controlled, disposable runtime test establishes it.
- The four firewall rules are network controls on Offline only. They do not remediate filesystem grants, and they do not scope to Online.

Potential bypass routes are therefore concrete: (1) a Codex command/script can attempt direct filesystem operations without using AARAN's `fileChange` callback; (2) the current project DACL authorizes the sandbox group for Modify; (3) host-launched Python can operate with the real user's rights; and (4) the current bridge lacks a workspace containment check for file-change targets. Whether sandbox token restrictions block route (1) in practice is unknown. The current direct-live setup is not acceptable.

### Architecture comparison

| Option | Boundary | Strength and cost | Decision |
|---|---|---|---|
| **A. Codex edits the live project** | Codex/App Server uses the real AARAN path; rely on thread read-only policy and per-diff approval. | Lowest code effort, but the host DACL currently grants sandbox Modify, Offline owns many objects, unrestricted host Python exists, and App Server diff application under read-only is unverified. A shell or bridge-path defect can bypass a UI-only control. | **Reject.** Do not point a task thread at the live project. |
| **B. Codex edits an isolated copy/worktree; AARAN reviews and applies diffs** | Codex gets a disposable working tree; the live root is a separate protected path. AARAN mediates promotion. | Strong practical boundary when direct sandbox writes to live are denied and the bridge enforces path containment. A Git worktree is space-efficient but shares Git metadata/object relationships; a disposable clone/copy gives simpler containment at higher disk cost. Requires safe diff handling, cleanup/recovery, and tests. | Viable; this is the simplest base architecture. |
| **C. Separate task workspace plus dedicated patch-application service** | Codex works only in scratch; a narrow AARAN-controlled patch service is the sole approved writer to live. | Strongest explicit separation: task execution cannot write live; the patcher accepts only user-approved, validated diffs. A standalone Windows service/process adds deployment, IPC, identity and recovery complexity. | **Recommended as a minimal C:** implement the patch service as a small, separately testable component in the trusted AARAN host first; use a disposable isolated worktree as the worker workspace. Do not add a privileged Windows service unless testing shows the host process cannot be a trusted control plane. |

The recommendation is the narrowest design that creates a real approval boundary: **separate Codex's workspace from the live AARAN tree and make a host-side patch component the only route for approved changes to reach live.** Do not grant the worker `Modify` to live. Whether the current App Server can be safely confined to the disposable workspace while its parent runs as the interactive user must be proven before gates change; if not, isolate the worker/App Server under a dedicated low-privilege Windows identity or stop and redesign. A worktree alone is not a security boundary.

The patch component should accept a specific user-approved change record, not a general path/command. Bind approval to task/turn/item ID, canonical relative path, operation, exact diff hash and expected pre-change content hash. Reject absolute paths, traversal, ADS, junctions/symlinks/reparse points, hard-link surprises, case-colliding paths, `.git`, CodexHome/secrets, and paths outside an allowlisted live root. Recheck path and content immediately before an atomic per-file apply; preserve reviewed ACL/metadata behavior; reject conflicts and unsupported rename/binary changes. The worker must not be able to invoke the live patcher directly. Do not blindly copy an entire workspace over live.

### Codex capability checks performed locally

- `codex --version` reports `codex-cli 0.174.0-alpha.17`.
- `codex sandbox setup --help` works and lists `--elevated`, `--current-user`, `--user`, and `--codex-home`. This verifies the installed CLI exposes the setup interface only; setup was not run and compatibility with the existing accounts/ACL state is not established.
- `codex app-server --help` exposes experimental App Server, stdio transport, configuration overrides (`-c`), and startup options. `codex sandbox --help` exposes restricted-token command execution and uninstall. Neither help output confirms the active backend.
- App Server JSON-RPC methods/events, including `thread/start` sandbox policy and file-change approvals, are described in the current official protocol documentation. We did not start App Server or generate a schema because doing so can create local state; exact RPC/mode support in this installed alpha remains unverified. The prior `codex doctor --json` finding was for default `%USERPROFILE%\.codex`, not AARAN CodexHome, and reported `sandbox backend=disabled`; it is not an AARAN runtime result.
- Windows 11 Home SKU support for this exact elevated helper remains undocumented/unconfirmed in the existing Stage B investigation. The existing machine-level provisioning has unknown provenance and must not be re-run as a compatibility experiment.

### Ordered implementation and verification plan (future approval required)

1. **Preserve the current state.** Keep both gates false. With administrator assistance where required, capture a protected backup of Git status/commit, all DACLs/owners for the root and descendants, unknown SID ACEs, local users/groups, firewall rule properties, registry hide values, and existing CodexHome/config. Use a restorable ACL/security-descriptor export and a separate content backup; verify the backup before any change. Do not run `icacls /reset`, take ownership recursively, or run Codex uninstall.
2. **Resolve the unknown ACL principals.** Ask an administrator to check offline domain/device history and any backup/image mapping for the two SIDs. Record the disposition of every ACE. If still unresolvable, preserve original descriptors and obtain human risk approval before removing/retaining them; `.git` deny ACEs do not make root grants safe.
3. **Repair the live-project ACL under an approved Windows change plan.** Restore ownership of Offline-owned project objects to the reviewed owner/admin principal; remove sandbox group/user Modify and `WRITE_DAC` paths from live; establish only reviewed real-user/SYSTEM/Administrators management and minimum sandbox read/execute. Preserve Git operations for the human account. Re-enumerate every object and verify no sandbox write-capable ACE or ownership remains. If the exact Codex helper would later re-expand these permissions, do not run it against live.
4. **Create the worker boundary.** Use a disposable clone/worktree outside the live root and outside CodexHome/secrets. Set ACLs so the task identity can modify scratch only and can read but cannot write/delete live. Keep machine-global Codex accounts/rules untouched until an administrator identifies their owner and documented helper compatibility is settled. Add a dedicated low-privilege App Server/worker identity only if tests show the current App Server parent could bypass the scratch/path boundary; document its profile, CodexHome and recovery consequences first.
5. **Implement the code boundary.** Separate `live_root` from `codex_workspace`; always pass scratch as `thread/start.cwd`. Fix `PermissionManagerBridge` path containment and symlink/reparse handling; fail closed on unknown change types and missing/mismatched diff data. Keep per-file preview and explicit approval. Add the narrow `PatchApplyService` to validate the exact diff/hash and write only to live after approval. Remove broad live-write paths from worker processes. Disable or separately sandbox `run_python`/`launch_python` in Codex-driven work; do not treat their script path check as process containment. Keep task execution/auth independent and false by default.
6. **Back up and roll back code/config.** Before implementation, commit/label or copy the known-good Stage A code and docs locally. Keep live source untouched during tests. On code rollback, restore only the reviewed AARAN files/config and discard the disposable worker tree. On Windows rollback, restore the saved per-object owner/DACL and registry/rule baselines selectively; never broad-reset ACLs. A Codex uninstall is not a full ACL rollback and is not the planned rollback mechanism.
7. **Test before enabling.** Unit-test canonical path validation, approvals bound to immutable diff/hash, stale-base conflicts, add/update/delete behavior, atomicity, ACL preservation, traversal/ADS/case alias/reparse/hard-link rejection, `.git`/secrets rejection, fail-closed malformed RPCs, approval denial, process cancellation, and duplicate/replayed approval IDs. Integration-test on a disposable clone with the real installed CLI and App Server: read-only task access, arbitrary shell/Python write attempts to live denied, scratch writes allowed only as intended, external path attempts denied, approved diff promoted exactly once, declined diff leaves live byte-for-byte unchanged, and no network access for Offline. Do not count a mocked test, echoed config, or successful readiness call as OS proof.
8. **Independently verify.** From an administrator-controlled host-side observer, inspect the actual App Server and spawned child process identities/tokens, restricted SIDs, effective permissions on live and scratch, firewall SID/filter behavior, and process descendants. Verify live content hashes before/after every denied test and verify exactly the approved file hashes after an approved promotion. Test path aliases/reparse points and restart/recovery. Have a human review redacted evidence before considering `sandbox_verified=true`; the gate change is a separate approval and is not in this plan.
9. **Authenticate only after security review and explicit separate approval.** First inspect the chosen account's plan, remaining Codex allowance, credit balance, purchased-credit/automatic-reload settings, and organizational limits. OpenAI documents that ChatGPT sign-in consumes the ChatGPT plan allowance/billing; an API key uses API pricing. Prefer the approved ChatGPT sign-in route if its plan and usage controls are acceptable; keep automatic credit reload/paid continuation off unless separately authorized. Do not put an API key in project config, environment inherited by workers, logs, or Git. Then sign in interactively only to the dedicated protected CodexHome, verify the expected account and model/usage mode, and submit a tiny controlled task only after separate authentication/task approval. `authentication_approved` remains false until then.

**Decision:** Build isolated-workspace + host-side approved patch application (minimal C). First resolve and remediate the live ACL/ownership state under an administrator-reviewed baseline; then implement path-bound diff handling and worker isolation; then run disposable-clone tests and independent token/access checks. Only after those pass should authentication and later gate review be considered. No Windows or project application changes are authorized by this investigation.

## Stage C remediation status (13 December 2026)

This section records a code-only response to the Stage C security review. No Windows accounts, permissions, ownership, firewall, registry, local policy, sandbox state, Codex authentication, or live task was changed. `sandbox_verified=false` and `authentication_approved=false` remain unchanged. The new `patch_workflow_enabled` control is also false in normal AARAN construction.

| Review item | Status | Current control / remaining blocker |
|---|---|---|
| App Server file-change to live tree | **Partially fixed** | File-change approvals are constrained to the disposable workspace and live promotion still requires the host patch service. Shell approval requests are now always declined. The normal task workflow is disabled. Real sandbox confinement of automatic/read-only command execution is still unverified. |
| Approval display spoofing | **Fixed for console control/bidi characters** | Target and diff text is escaped and line-prefixed; approval includes proposal digest. Unicode lookalike/confusable glyphs remain a general human-review limitation. |
| Path overlap | **Fixed for configured storage roots** | Before task persistence, canonical task-state, workspace-parent, rollback, and derived temp paths are checked against the live tree and each other. The workspace copy is written from scanned snapshot bytes. Runtime Windows handle identity is not proven. |
| Secret exposure | **Partially fixed** | Common local-only names/extensions are excluded; a heuristic scanner blocks likely keys/tokens/private keys and does not display values; non-text files are omitted/reported. Heuristics cannot guarantee detection of arbitrary or encoded secrets. |
| Crash recovery | **Partially fixed** | A durable journal tracks prepared/applying/in-flight/applied/complete/rollback state. A prior incomplete/unknown transaction or temp residue blocks later application. Recovery is manual only; never auto-overwrite changed/ambiguous files. Abrupt-crash integration testing is outstanding. |
| Windows path aliases | **Partially fixed** | Lexical checks reject traversal, ADS, reserved names, trailing dots/spaces, non-NFC/control components, casefold collisions and common short-name spellings. File-ID/final-path validation is not implemented. |
| Windows filesystem races | **Unresolved; fail-closed** | Path-based operations are not race-safe. `PatchApplicationService.apply` now refuses Windows writes until handle-relative, reparse-safe operations and stable file identity checks are implemented/tested. Microsoft provides relevant primitives (`FILE_FLAG_OPEN_REPARSE_POINT`, handle final-path lookup, handle-relative rename), but using them correctly, including ACL handling and race testing, remains unimplemented. |
| Temporary files | **Fixed for naming/location/ignore and blocking** | Unique `.aaran-tmp` files are outside the project in rollback transaction storage and Git-ignored. Leftovers are reported and block further application; they are never auto-deleted. Same-volume storage is required. |
| Tests | **Partially fixed** | Focused tests cover path rules, scanner behavior, sanitization, overlap rejection, command denial, approval binding and journal blocking. Windows mutation tests are explicitly skipped because the production backend fails closed; a real symlink test was also unavailable under this account. These limits are reported, not treated as passed Windows security claims. |

The exact changes, test counts and limitations are recorded in the remediation update in `docs/STAGE_5C_STAGE_A.md`. The Stage B findings about sandbox-account membership, Offline ownership, unresolved SIDs, group Modify grants and effective token behavior are still applicable. No app-level patch implementation substitutes for fixing those machine permissions and independently proving the worker token.

### Conditions before a controlled patch test

Do not enable task execution or a live-project patch until all of the following are reviewed and satisfied:

1. Resolve the two unknown SIDs and Offline-owned objects, then repair/verify the project ACL so sandbox identities cannot directly write/delete the live tree. Preserve a reviewed owner/DACL baseline and verify the effective ACL on every relevant file and directory.
2. Implement a Windows-native handle-based patch backend. Open each component without following reparse points; retain safe handles; verify final paths and stable volume/file IDs; perform relative create/rename/delete; preserve reviewed DACL semantics; and fail closed on unsupported filesystems/volumes. Validate this against Windows API documentation and actual NTFS tests, not mocked path checks.
3. Independently observe Codex App Server and descendant process tokens and prove direct writes to live AARAN, rollback data, task state, and neighboring workspaces are denied. Readiness JSON, requested sandbox mode, configuration, or this application's guard is not that proof.
4. Review scanner exclusions and heuristic coverage. Explicitly inspect reported excluded/unscanned paths and resolve every detected secret without putting values in reports/logs. Treat scan success as a useful filter, not proof that no secret exists.
5. Add real Windows junction/reparse swap, hard-link, ADS, short-name/case/Unicode alias, concurrent-writer, ACL, shell/child-process, and crash-injection tests. Perform them first on a disposable clone. Verify declined changes remain byte-for-byte unchanged and approved changes match reviewed hashes.
6. Verify durable-journal behavior after forced process termination at every operation boundary. If transaction state is incomplete or a temp residue exists, stop for manual comparison/recovery; do not auto-restore any path whose current content differs from both journal hashes.
7. Keep command requests denied until the independent OS boundary is proven. Authentication approval and sandbox verification remain separate approvals. Only after review may the new `patch_workflow_enabled` control and then, separately, existing gates be considered.

**Current decision:** Do not run a controlled task or patch-application test against the live project yet. The AARAN task workflow is blocked by default, and Windows patch application independently fails closed. Continue with the Stage B ACL/SID investigation and a reviewed native handle-safe backend before any test that writes to the live project.

## Stage C implementation record (12 December 2026)

The code portion of the recommended architecture is now implemented. This records application behavior only; the Windows ACL, identity, firewall, sandbox setup and runtime-token blockers above remain unresolved. Neither `sandbox_verified` nor `authentication_approved` was enabled. No Codex sign-in, task, setup, or Windows security change was performed.

### Implemented

- `aaran/codex/workspace.py` creates a per-task copy under `%LOCALAPPDATA%\AARAN\CodexWorkspaces\`, snapshots eligible live files and cleans only the task directory it created. It rejects reparse points and hard-linked files and omits local-only data. The helper explicitly documents that a separate directory is not OS isolation.
- `CodexTaskExecutor` uses the disposable copy as thread cwd, refuses a live-project overlap, and stores Codex task state outside the live tree under `%LOCALAPPDATA%\AARAN\TaskState\`. Production construction still sets both security gates false. `AppServerClient.start_thread` also rejects overlap with the supplied live root.
- `PermissionManagerBridge` validates each App Server file-change target under the disposable workspace, requires supported bounded diff data and a recognized operation, and declines malformed, outside, mismatched or unknown changes. An `accept` response therefore concerns the scratch copy only; it does not promote changes to the live project.
- `aaran/codex/patches.py` computes immutable add/modify/delete proposals from the initial snapshot and completed scratch tree. It binds the proposal ID, digest, change IDs, exact displayed diff, before hash and after content. The host requests an explicit per-file approval; deletions use the separate always-confirm `delete` action. The live project is revalidated before applying. Traversal, absolute/drive/alternate-stream paths, protected local-only targets, symlink/reparse points, hard links, directories, case-colliding proposal paths, stale hashes, altered proposals, binary/invalid UTF-8 content and oversized proposals are rejected.
- Rollback content and a manifest are written before live changes. Existing files are replaced atomically where the platform supports the operation; additions use no-overwrite creation; deletions move the original file into same-volume rollback storage. On failure, the service attempts compensating rollback. If rollback cannot safely restore state, it reports the recovery directory and leaves recovery material in place. The service resides in the AARAN host process and is not an independently privileged service.
- `agent.py` creates the dedicated Codex task repository outside the live project. The existing general task repository and unrelated AARAN workflows remain in place.

### Verification performed

- Focused command: `python -m unittest tests.test_codex_patches tests.test_codex_integration -v` — 38 tests passed; 1 symlink-creation test skipped because this Windows account could not create a test symlink.
- Full command: `python -m unittest discover -s tests -v` — 87 tests passed; 1 skipped for the same symlink-creation limitation.
- Tests cover valid add/modify/delete, declined changes, path traversal and absolute/drive/ADS paths, mocked reparse rejection, stale and altered proposals, approval binding, separate deletion approval, malformed/binary/oversized patches, rollback after injected failures, concurrent change detection, disposable workspace filtering, and App Server approval of scratch versus denial of live-project targets.
- Tests are automated unit/mock tests. They do not verify Codex process token restrictions, Windows ACL enforcement, actual App Server behavior, network isolation, task execution, or absence of an external race between hash check and filesystem operation. A true multi-file atomic transaction is not available; external processes can race individual operations. If recovery detects an intervening edit, it avoids overwriting that edit and can leave a partially applied set for manual recovery.

### Remaining ordered work before any gate changes

1. Administrator-assisted baseline and human disposition for both unresolved SIDs, Offline-owned objects, sandbox group Modify grants and current firewall/identity state; do not use blanket ACL reset or take-ownership commands.
2. Approve and apply a narrow live-project ACL repair so task workers cannot directly write/delete the live tree, while retaining the human/AARAN host's required rights. Confirm the Codex identities cannot write live and can access only the intended scratch area. Do not rerun setup until its ACL side effects on this exact machine have been reviewed.
3. Review and harden the rollback directory's Windows ACL and lifecycle. Keep rollback data outside the project; for deletion changes it must be on the same volume to preserve the original file object/DACL.
4. Run a controlled, disposable-clone integration test with the installed CLI after separate approval. Independently inspect the App Server/worker process token and prove direct live read/write/delete attempts are blocked, scratch behavior matches policy, approved promotion applies exact hashes once, declined proposals leave live unchanged, and outside paths/network are denied. Mocked tests are not evidence for this gate.
5. Review exception recovery, process cancellation, snapshot size/performance, and a real junction/reparse-point test on the host. The current in-process lock does not coordinate other AARAN processes.
6. Only after security evidence is reviewed should authentication be separately approved. First inspect account/plan usage limits and paid-credit/automatic-reload settings; sign in only to the protected dedicated CodexHome. Authentication and task execution remain separate approval stages.

**Current disposition:** The host-controlled patch boundary is implemented and unit-tested, but the machine is not yet safe to enable Codex task execution. Do not change either gate based on this code or its tests alone. Continue from Windows ACL/SID remediation and independent runtime verification.

## Sources

- [OpenAI Codex Windows sandbox guide](https://learn.chatgpt.com/docs/windows/windows-sandbox) - setup syntax, implementations, platform matrix, fallback and troubleshooting.
- [OpenAI engineering: Building a safe, effective sandbox to enable Codex on Windows](https://openai.com/index/building-codex-windows-sandbox/) - elevated identities, DPAPI-stored credentials, firewall and ACL design.
- [OpenAI Codex App Server docs: Windows sandbox setup](https://learn.chatgpt.com/docs/app-server) - readiness and asynchronous setup events; these are not runtime isolation proof.
- [OpenAI Codex CLI reference](https://learn.chatgpt.com/docs/cli/reference) - uninstall scope and retained Codex home/filesystem permissions.
- [OpenAI configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference) and [managed configuration](https://learn.chatgpt.com/docs/enterprise/managed-configuration) - admin-enforced requirements and permission profile constraints.
- [Microsoft Windows Sandbox overview](https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/) - Home does not support the distinct Windows Sandbox VM feature.
- [Current upstream Windows sandbox setup source](https://github.com/openai/codex/blob/main/codex-rs/windows-sandbox-rs/src/setup.rs) and [ACL provisioning source](https://github.com/openai/codex/blob/main/codex-rs/windows-sandbox-rs/src/setup_provisioning.rs) - implementation detail; upstream `main` may differ from installed CLI `0.174.0-alpha.17`.
- [Codex App Server protocol and approvals](https://learn.chatgpt.com/docs/app-server) - thread policies, `fileChange` items and approval request flow; client acceptance is an App Server decision, not a host-side patcher.
- [Codex and ChatGPT plan billing](https://help.openai.com/en/articles/20001275-chatgpt-work-and-codex) and [Codex credits](https://help.openai.com/en/articles/12642688-using-credits-for-flexible-usage-in-chatgpt-personal-plans) - ChatGPT plan usage versus API-key pricing and optional credits/automatic reload.
- Public issue reports (non-authoritative) describe Home builds and occasional ACL/setup problems; they are cautionary reports, not a compatibility guarantee or proof of this machine's behavior.

## Current Windows security investigation (read-only, 13 December 2026)

This update records a fresh local inspection after the software remediation. No Windows or project security settings were changed. No setup, authentication, Codex task, inference, sandbox write probe, or permission test under the Online account was run. `patch_workflow_enabled=false`, `sandbox_verified=false`, and `authentication_approved=false` remain required. This inspection does not establish OS-level isolation.

### Plain-English summary

The two enabled local sandbox users are members of `CodexSandboxUsers`. That group still has an explicit inheritable `Modify` allow on the AARAN root, inherited by all 332 enumerated descendants. At the ordinary Windows DACL layer, this authorizes file writes and deletions by members. Whether Codex's restricted process token removes or blocks those rights is unknown and was not tested. The AARAN project must therefore continue to be treated as writable by a sandbox process until an independently approved, disposable test proves otherwise.

The two previously unresolved SIDs remain unresolved. Each has explicit inheritable `Modify` at the project root; `.git` contains additional explicit Deny entries for them. Do not remove or rewrite these entries until an administrator identifies their owners and dependencies. Offline currently owns 190 objects in the project tree, including source, Git metadata, backups, documentation, tests, and generated bytecode. Ownership is not proof of who created those objects. The earlier count of 155 is stale; the fresh scan differs by 35 objects, with most of the increase appearing under `backups`.

Four enabled Offline-only firewall rules were confirmed. They block the described traffic for the Offline SID but do not establish filesystem isolation and do not apply to Online. The current CLI is `codex-cli 0.177.3`; its local diagnostic says the sandbox backend is `disabled`. The installed CLI exposes legacy elevated setup syntax, but no setup was run. The actual Windows product/edition signals conflict, and DISM/CIM edition confirmation requires an elevated administrator inspection.

### Accounts, groups, SIDs, and profiles

Read-only `Get-LocalUser`, `Get-LocalGroupMember`, `whoami`, and ProfileList inspection returned:

| Principal | SID | Status / membership | Profile path |
|---|---|---|---|
| `CodexSandboxOffline` | `S-1-5-21-2897923487-2825425353-99218681-1005` | Local, enabled, password required; member of `CodexSandboxUsers`; current interactive identity during inspection | `C:\Users\CodexSandboxOffline` |
| `CodexSandboxOnline` | `S-1-5-21-2897923487-2825425353-99218681-1006` | Local, enabled, password required; member of `CodexSandboxUsers` | `C:\Users\CodexSandboxOnline` |
| `CodexSandboxUsers` | `S-1-5-21-2897923487-2825425353-99218681-1004` | Local group; its description is `Codex sandbox internal group (managed)`; contains exactly Offline and Online in the local group query | N/A |

Both user profile paths exist and ProfileList maps each SID to the corresponding path. Local account creation timestamps and creator/provisioning provenance were not available from the permitted queries; it is not proven who created these accounts. The active Offline token lists `CodexSandboxUsers` as enabled, but this ordinary token listing is not a measurement of the restricted token used for a Codex command.

### Unresolved SIDs and project ACL

The unresolved SIDs remain exactly:

- `S-1-5-21-3787701353-3763452767-97958506-2044859627`
- `S-1-5-21-761225134-1913169913-104346407-1028894497`

Neither SID translated to a current local account/group. Their different machine-SID prefixes suggest they are not principals from the current machine's local account namespace, but do not identify their origin. The project root has an explicit `Allow Modify, Synchronize` ACE for each SID, inheritable by files and directories. At `.git`, each has explicit Deny ACEs for delete/write-related rights, including an inherit-only deny entry; both also inherit their root Modify allow. The Deny entries apply to those SIDs and do not neutralize the separate sandbox-group allow.

The recursive read-only ACL scan enumerated 333 filesystem objects (root plus descendants), with no ACL-read failures. `CodexSandboxUsers` has one explicit root ACE: `Allow Modify, Synchronize`, container-inherit and object-inherit, no propagation restriction. It is inherited on the other 332 objects; no explicit group ACE was found on a descendant. This is why the group has Modify throughout the tree: the root ACE propagates to all project directories and files. Windows' ordinary DACL evaluation therefore grants both group members Modify on the project, including `.git`; the current user's `whoami` confirms group membership. The effective rights of Codex's restricted child token remain unverified.

The unresolved explicit ACEs were found on the project root and `.git`; descendants also carry the inheritable root grants. No remediation is proposed here because the identities and dependencies have not been established. The `.git` Deny entries are not evidence that the two sandbox users are denied access; those sandbox users are separate SIDs.

### Offline-owned object inventory

The fresh scan found **190** Offline-owned objects: **49 directories and 141 files**. Top-level grouping (counts include all descendants under each named path):

| Location | Objects |
|---|---:|
| `.git` | 26 |
| `aaran` | 59 |
| `backups` | 69 |
| `config` | 2 |
| `docs` | 9 |
| `tests` | 16 |
| Root files and `__pycache__` | 9 |

The owned items include Git internals, source and test files, backups, Markdown documentation, JSON/sample files, and generated `.pyc` files (37 were identified). The folders include `.git`, `aaran`, `backups`, `config`, `docs`, `tests`, and nested Python cache directories. This broad spread is consistent with past Offline-context file creation or copying, but the owner field does not record creator, time of ownership transfer, or cause. The earlier 155-object audit was a point-in-time count; the current +35 is concentrated mostly in `backups` (+29 compared with its recorded earlier count), with smaller increases in `aaran` and `tests`. Exact causal attribution is unknown. Do not take ownership or recursively reset permissions based on these counts.

### Firewall rules

The Windows Firewall COM API returned four matching rules; all are enabled, `Block`, and apply to all profiles (`Profiles=2147483647`). Every rule's `LocalUserAuthorizedList` scopes it to Offline SID `...-1005`; none scopes to Online. Rules:

| Name | Direction | Protocol / scope | Result |
|---|---|---|---|
| `codex_sandbox_offline_block_inbound` | Inbound | All protocols (`256`); all local addresses; remote ranges exclude IPv4 loopback and include IPv6 ranges except loopback | Block inbound non-loopback traffic for Offline |
| `codex_sandbox_offline_block_outbound` | Outbound | All protocols (`256`); all local addresses; remote ranges exclude IPv4 loopback and include IPv6 ranges except loopback | Block outbound non-loopback traffic for Offline |
| `codex_sandbox_offline_block_loopback_tcp` | Outbound | TCP (`6`); local ports `*`, remote ports `1-65535`; remote loopback `127.0.0.0/255.0.0.0,::/127` | Block Offline loopback TCP |
| `codex_sandbox_offline_block_loopback_udp` | Outbound | UDP (`17`); local and remote ports `*`; same IPv4/IPv6 loopback scope | Block Offline loopback UDP |

These are user-scoped network rules, not file permissions. Their effective behavior for a specific process, other protocols, services, or traffic interception was not traffic-tested. The COM inspection succeeded without elevation; comprehensive effective-firewall policy and policy-store provenance were not independently verified.

### OS edition and Codex backend evidence

Local observations:

- `Get-ComputerInfo` reports `WindowsProductName=Windows 10 Home`, `WindowsEditionId=Core`, and `WindowsVersion=2009`; its OS version/build fields were blank.
- The current-version registry key reports `ProductName=Windows 10 Home`, `EditionID=Core`, `DisplayVersion=26H2`, `CurrentBuild=26300`, `UBR=9974`, `InstallationType=Client`; `[Environment]::OSVersion` reports `10.0.26300.0`.
- A previous Stage B inspection recorded a Win32 OS result as Windows 11 Home, SKU 101. This session's `Get-CimInstance Win32_OperatingSystem` was denied with WMI access denied (`0x80041003`). The current `dism /online /Get-CurrentEdition` read-only query returned error 740 because DISM requires elevation. Therefore the exact present product name, edition, and OS SKU are **not independently reconciled**. The registry's `Core` identifies the Home-family edition but is not a substitute for the failed independent SKU query.
- `codex --version` reports `codex-cli 0.177.3`, executable under the VS Code extension's Windows x64 bundle. `codex sandbox --help` describes a legacy Windows restricted-token command runner; `codex sandbox setup --help` exposes `--elevated`, `--user` / `--current-user`, and `--codex-home`. These help commands confirm CLI syntax exists, not successful setup or active isolation.
- `codex doctor --json` reports the sandbox backend as `disabled` (the filesystem and network helper labels say `restricted`). This is a diagnostic of current configuration/readiness only; no backend was active or independently verified. The feature listing marks the older `elevated_windows_sandbox` and `experimental_windows_sandbox` flags removed/false. Do not infer an active backend from account/rule presence, setup syntax, or doctor readiness.
- The OpenAI Windows sandbox guide describes `mxc` and legacy `elevated`, gives a Windows 11 recommended baseline, and says elevated requires administrator-approved setup. It does not provide a Windows Home versus Pro support distinction for the elevated backend. Windows 11 Home support for this exact CLI build and machine is therefore **not specifically established by the published edition matrix**. The device's inconsistent edition evidence further prevents an exact compatibility conclusion. MXC availability on this exact device is also unknown.

No project `.sandbox-secrets` directory was found. `%LOCALAPPDATA%\AARAN\CodexHome` was also absent. The ordinary `%USERPROFILE%\.codex` exists, is owned by the human account, and its ACL contains an explicit read/execute grant for `CodexSandboxUsers` plus inherited Administrators Full Control. This is a direct local credential-exposure concern: whether those group members can actually read files under the Codex user context is not proven, but the DACL grants the group directory read/traverse. Do not authenticate to this CodexHome or start tasks until its contents and effective access are reviewed by an administrator; no credential values were read or reported.

### Access outside the disposable workspace: known and unknown

- **Live AARAN project:** the ordinary project DACL permits sandbox group Modify and Offline owns project objects. This creates a real potential direct-write path independent of AARAN's approval bridge. Restricted-token behavior is unknown. Do not run Codex against the live project.
- **User profile / secrets:** local sandbox profile directories exist. The project's ACL does not answer access elsewhere. `%USERPROFILE%\.codex` explicitly grants the sandbox group ReadAndExecute; actual file-level effective access and the consequences for credential stores were not tested. `%LOCALAPPDATA%\AARAN\CodexHome` and project `.sandbox-secrets` were absent at inspection time.
- **Other paths:** no complete effective-access map was obtained for all user-profile, application-data, browser, SSH, cloud, or other secret paths. Filesystem grants, Windows restricted token, AppContainer/MXC policy, process inheritance, and child-process behavior need independent verification. A backend readiness result is not proof of active backend enforcement.
- **AARAN bridge:** Stage A/C code can constrain the app-server file-change callback and host patch service, but those application checks cannot prevent a process from issuing shell or child-process filesystem operations. The current software gate remains false; direct execution must remain blocked pending OS proof.

### Administrator-only and unresolved checks

The following should be performed by an administrator in a separately approved read-only session before any configuration change: independently query `Win32_OperatingSystem` and `DISM /Online /Get-CurrentEdition`/SKU; inspect security descriptors and token privileges for both sandbox identities; identify the two unresolved SIDs from local/domain/backup records; determine local account creation/provisioning provenance; inspect complete effective access to `.codex`, sandbox profiles, `%LOCALAPPDATA%`, and secret-bearing directories; and export effective firewall policy with policy source. Do not elevate from this session. No attempt was made to sign in as Online or impersonate either sandbox account.

### Safe setup plan and rollback, for later approval only

1. Freeze all three gates at false. Preserve a read-only baseline of account/group membership, profile paths, full ACLs and owners for AARAN, `.git`, CodexHome, both sandbox profiles and rollback storage, firewall policy, local security rights, registry values, installed Codex version and configuration. Record hashes of the baseline report. Resolve the SIDs and account provenance before touching permissions.
2. Decide the supported backend from an administrator-confirmed OS edition/build and the current official compatibility matrix. Prefer a backend explicitly supported on this exact build. If elevated is selected, review the exact installed-version setup implementation and every proposed ACL, account, firewall, registry, policy/logon-right and profile change before execution. Do not use prior setup side-effect assumptions as evidence.
3. Use a dedicated, uncredentialed CodexHome. Create it only after deciding and protecting its ACL; protect any `.sandbox-secrets` with an explicit, narrow ACL and verify no sandbox-group read access. Do not use the human `%USERPROFILE%\.codex` because its current DACL grants sandbox-group read/traverse.
4. Keep Codex tasks in disposable workspaces outside AARAN and protected from access by other tasks. Before any controlled test, ensure workers cannot write the live root, `.git`, user credentials, backups, or unrelated user-profile locations. Preserve the host patch service as the sole path for approved promotion. First tests use synthetic non-secret files and prove both allowed scratch writes and denied live/user-secret reads/writes/deletes, including child processes; independently inspect the actual process token and effective backend.
5. If approved later, export/record pre-change configuration and take a recoverable copy of the AARAN ACL/security descriptors and any target config—not a blanket copy of credentials. Run only documented setup for the verified backend and specified user/CodexHome. Re-capture all state, compare every changed ACE/account/rule/policy/registry value, run approved controlled verification, and stop if any unreviewed change appears.
6. Rollback is not assumed to be a single command. Stop Codex and worker processes first. If setup has been explicitly approved, `codex sandbox uninstall` may remove legacy machine-wide sandbox accounts/network rules, but official guidance says it does not restore all filesystem ACLs or remove the Codex home. Compare against the recorded baseline and restore only individually reviewed values using the approved administrative recovery plan. Preserve data and logs; never recursively reset ownership/ACLs, delete unknown files, or overwrite user changes automatically. If restoration cannot be verified, keep all gates false and seek administrator recovery.

### Exact next actions, safe order

1. Keep `patch_workflow_enabled=false`, `sandbox_verified=false`, and `authentication_approved=false`; do not start an App Server task.
2. Obtain administrator-assisted read-only confirmation of OS edition/SKU, unresolved SID ownership, account provenance, effective token, CodexHome access, full ACL/security-right state, and firewall policy source.
3. Review and approve a narrowly scoped remediation plan for the explicit project and CodexHome ACLs; do not change ownership or remove unexplained ACEs until their purpose is identified.
4. Confirm the installed backend's support for the verified Windows edition/build and review its exact setup side effects and rollback state.
5. Only after the above, separately approve any Windows changes and perform disposable-workspace isolation tests with independent process-token and filesystem/network verification.
6. Separately review authentication and usage/billing controls. Keep authentication approval false until explicitly approved.
7. Enable no gate until evidence and recovery readiness have been reviewed by the human operator.

## Final Windows prerequisite investigation (read-only, 13 December 2026)

This section supersedes the earlier uncertainty about whether this OS is Windows 10 or Windows 11 and the earlier assumption that the CLI was using the interactive user's `.codex` directory. All work was read-only except this documentation update. No account, ACL, ownership, firewall, policy, registry, feature, or sandbox setting was changed. No Codex task, App Server, inference, authentication, or write probe was run. The only content-access check was opening a read handle to the auth file and immediately closing it without reading bytes. Keep `patch_workflow_enabled=false`, `sandbox_verified=false`, and `authentication_approved=false`.

### Verdict

**This PC is not ready for Codex sandbox provisioning or AARAN authentication.** The OS is identifiable as Windows 11 Home, version 26H2, build 26300.9974, with SKU 101 recorded by the earlier Win32 query. That OS evidence alone is encouraging for Windows 11 support, but the installed Codex context currently reports `sandbox backend=disabled`; its active CodexHome has no `config.toml`, while the human profile has an `elevated` setting that the inspected CLI invocation is not loading. The live project remains writable through the sandbox group DACL, Offline owns 192 project objects, two unknown SIDs have project permissions, and the human profile's existing Codex auth file is readable by the sandbox group at the DACL level. The current Offline process successfully opened a read handle to that file. These are blockers independent of whether elevated setup is supported.

### 1. Windows version, edition, and SKU

Current read-only sources agree on the numeric release data: the registry reports `DisplayVersion=26H2`, `CurrentBuild=26300`, `UBR=9974`, and `EditionID=Core`; `[Environment]::OSVersion` reports `10.0.26300.0`. Microsoft's Windows 11 release record identifies build **26300** as **Windows 11 version 26H2** and includes **26300.9974** as a November 2026 release. This resolves the product family as Windows 11 rather than Windows 10. The `ProductName=Windows 10 Home` string from `CurrentVersion` and `Get-ComputerInfo` is inconsistent with that release/build mapping and is not a reliable product-family discriminator on this installation; why this registry string remains Windows 10-labelled is not established.

`EditionID=Core` is the Home edition family. The prior Stage B Win32 result recorded `OperatingSystemSKU=101`, Microsoft's `PRODUCT_CORE` Home SKU. This is consistent with `Core`; it is **historical evidence** because the current `Get-CimInstance Win32_OperatingSystem` query was denied (`0x80041003`) and `dism /online /Get-CurrentEdition` returned error 740 (elevation required). The current session therefore could not independently re-read SKU 101 or DISM's edition. Exact build/revision and Home edition are supported by the current registry plus Microsoft's build record; the SKU number is supported by the prior WMI result and must be re-confirmed by an administrator if a fresh independent SKU reading is required.

Sources: [Microsoft Windows 11 release information](https://learn.microsoft.com/en-us/windows/release-health/windows11-release-information) (version 26H2/build 26300 and 26300.9974); [Microsoft Win32_OperatingSystem reference](https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/win32-operatingsystem) (OS SKU is a read-only WMI property and SKU 101 is PRODUCT_CORE); [Microsoft GetProductInfo SKU table](https://learn.microsoft.com/en-us/windows/win32/api/sysinfoapi/nf-sysinfoapi-getproductinfo).

### 2. Unresolved SIDs and their permissions

Both SIDs were rechecked against the current local account list, SID translation, and ProfileList. Neither translates to a name, is a current local user/group, nor has a ProfileList entry:

- `S-1-5-21-3787701353-3763452767-97958506-2044859627`
- `S-1-5-21-761225134-1913169913-104346407-1028894497`

They are not current local principals. Their different machine-SID prefix makes a stale/deleted principal from another machine or an external/domain principal plausible; the available evidence cannot distinguish those origins or prove deletion. Administrator/domain history, backups, and any former machine or account mapping are needed.

Each has an explicit root `Allow Modify, Synchronize` ACE with container and object inheritance. Thus, wherever inherited and not overridden, the ACE permits reading, creating/changing, and deleting project objects. At `.git`, each SID also has explicit Deny entries for write/delete-related rights (including an inherit-only deny entry); these narrow the `.git` permissions but do not cancel the root grant elsewhere. No ACE was altered. Exact effective access for these unknown identities cannot be established without resolving their token membership and evaluating Windows access checks.

### 3. Offline ownership: updated count and likely explanation

A fresh recursive owner scan covered 335 project objects with no ACL-read errors. It found **192** objects owned by `CodexSandboxOffline`: **50 directories and 142 files**. This is 37 more than the 155-object point-in-time count recorded in the prior Stage B audit. The two-object difference between the previous report's 190 and this current count is the later audit backup directory and its document copy under `backups\stage5c_windows_investigation_20261213`.

| Affected top-level path | Offline-owned objects | Object types present |
|---|---:|---|
| `.git` | 26 | Directories/files, including Git metadata |
| `aaran` | 59 | Directories and Python source/cache files |
| `backups` | 71 | Directories, Markdown, Python and other backup files |
| `config` | 2 | Configuration/sample files |
| `docs` | 9 | Directories and Markdown files |
| `tests` | 16 | Directories, Python source and generated bytecode |
| Root files and `__pycache__` | 9 | Root files and cache directory/files |

The file-type inventory includes 70 `.py`, 37 `.pyc`, 14 `.sample`, 13 `.md`, two `.json`, two `.gitignore`, one `.bat`, and three extensionless files, in addition to 50 directories. Compared with the earlier 155 count, the recorded top-level increases before the audit backup were `aaran` +4, `backups` +29, and `tests` +2; other recorded categories were unchanged. This audit backup then added two more owned objects under `backups`.

The current PowerShell inspection process identifies as `Luka_PC\CodexSandboxOffline`, has the `CodexSandboxUsers` group enabled and a medium integrity label, and is not an administrator. That makes creation of new files during prior AARAN work under the Offline identity a strong explanation for the added source, tests, backups, and generated bytecode. Owner metadata does not record creator or history, and this investigation did not recover an audit trail proving which process created each item. OpenAI's public description of legacy setup discusses sandbox accounts, ACLs, firewall rules, and local policy; it does not describe taking ownership of the whole application project as a normal provisioning outcome. Therefore the broad project ownership is a **configuration/working-directory concern**, most consistent with Codex/AARAN work having written into the live project under Offline, not a verified expected setup side effect. Do not restore ownership recursively without a separately reviewed, object-specific plan.

### 4. Effective filesystem access: evidence and limits

- **AARAN live tree:** `CodexSandboxOffline` SID `...-1005` and `CodexSandboxOnline` SID `...-1006` are enabled local accounts and both members of `CodexSandboxUsers` SID `...-1004`. The group has explicit root `Allow Modify, Synchronize` with object/container inheritance, inherited by the project descendants. That ordinary DACL layer authorizes group members to modify the project. The Offline identity owns the objects listed above. No write was attempted. No App Server or Codex child task token was inspected; therefore it is **not established** whether an elevated restricted token or other runtime control blocks the writes in practice.
- **Inspection token:** `whoami /all` for the current inspection shell showed the Offline SID, enabled sandbox-group SID, medium integrity, and no administrator group. It did not provide a token for a Codex App Server child process or an Online logon. This is not proof of the sandbox's restricting SIDs or active process isolation.
- **Unresolved SIDs:** their project grants are described above, but effective access cannot be determined without identifying the principals and evaluating the actual tokens.
- **Other files:** no complete effective-access map was made for all profile, application-data, browser, SSH, cloud, or system-secret paths. DACL inspection alone cannot prove an App Server child process's effective access.

### 5. Codex backend: active home, options, and support

The installed CLI is `codex-cli 0.177.3`, launched from the VS Code extension bundle. No App Server was started. The following read-only evidence explains the disabled result:

- The human-shell `USERPROFILE` environment variable is `C:\Users\rodin`, and `C:\Users\rodin\.codex\config.toml` contains `[windows] sandbox = "elevated"`.
- `codex doctor --json`, however, reports the invocation's active `CODEX_HOME` as `C:\Users\CodexSandboxOffline\.codex`. In that actual CodexHome, `config.toml` is missing; only `.sandbox`, `tmp`, and `cap_sid` were present at the top level. Its `.sandbox` contains two 58-byte dated logs; their contents were not read. `%LOCALAPPDATA%\AARAN\CodexHome` is absent. `[Environment]::GetFolderPath('UserProfile')` also resolves to the Offline profile while the inherited `USERPROFILE` variable says `C:\Users\rodin`.
- Doctor reports `sandbox backend=disabled`, filesystem/network sandbox labels `restricted`, and no config file at the active Offline CodexHome. The most direct explanation is that the elevated setting is in a different CodexHome and is not loaded by this invocation. Doctor does not expose a more specific cause, and active thread overrides were not inspected. This is a configuration/home mismatch, not evidence that an elevated or MXC backend is ready.
- `codex sandbox setup --help` exposes the legacy `--elevated`, `--user`/`--current-user`, and `--codex-home` interface. This proves only that the CLI has the command syntax; no setup was run. The feature list reports the legacy feature flag as removed/false and MXC preference as under development/false. The supported current Windows choices in OpenAI's guide are `mxc` (recommended where compatible), `elevated` (legacy admin-provisioned fallback), and `unelevated` (weaker fallback). The guide says Windows 11 is the recommended baseline, elevated setup needs administrator approval, and required local account/group creation, firewall changes, and logon rights must be permitted. It does not publish a Windows Home-versus-Pro exception for elevated setup; exact elevated support on this particular Home build is not specifically guaranteed in the guide.
- OpenAI's guide states MXC capabilities are being rolled out and lists Windows 11 24H2 build 26100.9278 and 25H2 build 26200.9278 as introduction baselines; this PC's Windows 11 26H2 build is newer. A build number alone does not prove the MXC capability is installed/enabled or policy-permitted. The documented one-command MXC compatibility probe launches a sandboxed process; it was not run under this read-only/no-task investigation. Thus MXC readiness and actual runtime enforcement are unknown.

Sources: [OpenAI Windows sandbox guide](https://learn.chatgpt.com/docs/windows/windows-sandbox) (backend choices, configuration, MXC build prerequisites, elevated prerequisites and readiness probe); [OpenAI Inside the Codex sandbox](https://openai.com/index/inside-the-codex-sandbox/) (MXC migration and legacy persistent state); current CLI help/doctor output above. Published support is platform guidance, not proof of runtime state on this machine.

### 6. Human Codex credentials and the profile mismatch

The investigation intentionally did not read any credential contents. It found:

- `C:\Users\rodin\.codex\auth.json` exists and is 4,125 bytes. The file name and location identify it as an authentication-state file; its contents and exact token/account status were not inspected.
- `CodexSandboxUsers` has an explicit `ReadAndExecute, Synchronize` ACE on `C:\Users\rodin\.codex`; that grant is inherited by the auth file. The auth file has no separate deny for the group. A read-only attempt by the current `CodexSandboxOffline` process successfully opened a read handle and immediately closed it without reading bytes. Therefore **the current Offline account process can access the auth file**, which is stronger than an ACL-only inference.
- Online is also a member of the same enabled group and is covered by the same DACL allow. Its ordinary-token access is therefore authorized by the DACL, but no Online sign-in or token-level open test was performed. Neither account's access under an actual Codex restricted child token was tested. This distinction must remain explicit; it does not reduce the verified exposure of the current Offline process.
- The sandbox group also has an explicit inheritable `Modify` ACE on `C:\Users\rodin\.codex\.sandbox`; the ACL scan found inherited group Read/Execute through most of the `.codex` tree and some inherited Modify within `.sandbox`. Two ACL entries in the 5,104-object `.codex` traversal could not be read. The scan was metadata/ACL-only; no file values were displayed.
- The active Codex CLI home `C:\Users\CodexSandboxOffline\.codex` has no `auth.json` and no `config.toml`; no `C:\Users\CodexSandboxOnline\.codex` exists. The intended AARAN home `C:\Users\rodin\AppData\Local\AARAN\CodexHome` is absent. No project `.sandbox-secrets` was found. Do not authenticate to the human `.codex` or let sandbox users reuse it.

This is a **pre-authentication blocker**: before any AARAN authentication, use a dedicated CodexHome with a reviewed narrow ACL; ensure both sandbox identities cannot read the human auth file or other human credentials; verify that denial with actual account/token access checks; and confirm AARAN App Server loads the dedicated home rather than an inherited or mismatched profile.

### Remaining administrator-only checks

1. Independently rerun `Get-CimInstance Win32_OperatingSystem` for Caption/Version/BuildNumber/OperatingSystemSKU and `DISM /Online /Get-CurrentEdition`; prior current-session errors were WMI `0x80041003` and DISM `740`.
2. Inspect the two SIDs against domain/device history, backups, and local account deletion records; determine account/group creation provenance and relevant Security log history where retained.
3. Inspect complete process-token details/restricting SIDs for the actual Codex App Server and worker child processes, and obtain effective-access checks for Offline and Online on the live project, human `.codex`/`auth.json`, dedicated CodexHome, scratch workspace, and unrelated user-profile paths. This requires a controlled disposable test and administrator-side observation; do not test by writing to the live project.
4. Confirm effective firewall policy source and required logon rights, and independently determine whether MXC capabilities are present/policy-enabled or elevated setup is supported on this exact Home installation. Do not run the MXC probe or elevated setup until separately approved.

### Required fixes before authentication or task execution

1. Keep all gates false. Do not launch App Server against the live project or authenticate to either existing CodexHome.
2. Resolve/document both unknown SIDs and all root/`.git` ACE purposes. Review, then separately approve a narrow live-project ACL plan that ensures sandbox worker tokens cannot modify/delete the live tree or `.git`; do not blanket-reset ACLs or take ownership.
3. Remove the human `.codex` credential exposure only through a reviewed Windows change plan. The safe design is a new dedicated AARAN CodexHome with explicit ACLs that deny sandbox identities access to human credentials and protect `.sandbox-secrets`; verify using actual token access checks before adding credentials.
4. Correct the CODEX_HOME mismatch explicitly in the approved AARAN App Server launch environment. Confirm the selected config file contains only the intended backend choice, and inspect the effective config without falling back to unelevated or unrestricted execution.
5. Decide the backend only after confirming machine capability and policy. Prefer MXC if the exact machine capability is present and independently verified; otherwise obtain authoritative confirmation for elevated setup on this Windows 11 Home build and review setup effects against the existing accounts, ACLs, firewall rules, profile, and unknown SIDs. The current state is not a clean baseline for rerunning setup.
6. Confirm the chosen identity cannot read user profile secrets and cannot write live AARAN, while it can write only its disposable workspace. Independently inspect process and child-process tokens, verify deny behavior on protected paths, and test only with synthetic files in disposable locations. Then separately review usage/billing before any authentication approval.

### Proposed provisioning and rollback sequence (not authorization to execute)

**Provisioning plan:** (1) administrator-assisted read-only state capture; resolve unknown SIDs and confirm exact Windows/SKU; (2) human-approved, path-specific remediation of project and human-CodexHome ACLs while preserving the real user's/SYSTEM's reviewed rights; (3) create/protect a dedicated empty AARAN CodexHome and disposable worker workspace; (4) decide MXC versus elevated from the exact machine's supported capability and policy, not from account presence or CLI help; (5) if elevated is selected, review the matching 0.177.3 helper behavior and all exact account, group, ACL, owner, firewall, logon-right, registry/policy and CodexHome changes before setup; (6) provision only after separate approval; (7) compare before/after state and run independently observed disposable tests; (8) consider authentication only after all protected-path reads/writes are denied and the dedicated home/backend are verified.

**Rollback plan:** before any approved change, export a protected per-object security-descriptor baseline including owner and DACL (and SACL where admin access permits), save local account/group membership and relevant logon-right/policy state, export firewall rule properties and relevant registry/config values, and create a verified content backup of affected non-secret files. Stop Codex processes before rollback. Compare state and restore only the exact changed objects/values from the baseline; do not recurse a blanket ACL reset, delete unknown files, or overwrite intervening user changes. `codex sandbox uninstall` is not a complete rollback: it can remove legacy accounts/network rules but does not restore all project/home ACLs. Retain recovery materials and keep gates false until the comparison is clean.

### Safest next action

Ask an administrator to conduct the four read-only checks above and produce a reviewed baseline, beginning with the human `.codex` credential access and the current project ACL/unknown SIDs. Do not provision or authenticate yet. After those results, approve one narrow remediation plan and select a backend based on verified support and capability. The current machine is **not ready** for provisioning, and no evidence from this investigation justifies changing any gate.

