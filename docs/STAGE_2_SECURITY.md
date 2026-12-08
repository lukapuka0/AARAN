# Stage 2: centralized permissions and safety

`security.PermissionManager` is the shared policy decision point for AARAN's
current tools and planned high-risk action categories. Tool methods delegate
authorization to it before performing the operation.

## Current policy

- **Observe:** workspace inspection and in-memory planning are permitted;
  writes, deletion, program execution, and launches are denied.
- **Assist:** workspace writes require per-action approval; execution and
  launches require approval. Workspace reads are permitted.
- **Autonomous:** workspace writes are allowed without repeated prompts.
  Python execution and launches require explicit approval unless an approved
  task is active. An approved task does not grant deletion, external access,
  installation, settings, shell, or sensitive-cloud permissions.
- Access to files outside the workspace prompts in all modes. External paths
  are acted on only after approval. Python execution and launch remain limited
  to the workspace even if the user approves an external path.
- Deletion always asks for a separate approval and is denied in Observe mode.
- Installation, Windows settings changes, risky shell commands, and sensitive
  cloud disclosures have central approval decisions. AARAN does not yet expose
  executors for installation, settings changes, shell commands, or cloud
  providers.

The default is now `assist`, matching the help text and its approval behavior.
The existing `aaran.bat`, `agent.py`, and `main.py` entry points remain.

## Limits

This is an application-level gate, not an OS sandbox. A user-approved Python
program inherits the current Windows account's normal permissions and can
perform actions outside AARAN's built-in file tools. The current implementation
does not inspect Python source before execution, does not classify sensitive
text automatically, and has no cloud provider or shell/install/settings
executor. Future callers must label sensitive cloud payloads and route every
new action through `PermissionManager`; enforcement cannot be claimed for
actions that do not yet exist.
