# Architecture map

| Boundary | Existing implementation | Direction |
| --- | --- | --- |
| Model access | [Model registry and router](../docs/STAGE_4_MODELS.md) | Capability-based selection independent of agent selection. |
| Agent execution | [Adapter registry and agent contracts](../docs/STAGE_5D_AGENT_ARCHITECTURE.md) | Select replaceable, explicitly scoped agents; staging is not an OS sandbox. |
| Task state | [Task domain](../docs/STAGE_3_TASKS.md) and [broker contract](../docs/TASKSTATE_BROKER_PROTOCOL.md) | Keep state independent of process; broker production transport is not established. |
| Permissions | [Central permissions](../docs/STAGE_2_SECURITY.md), [Windows sandbox notes](../docs/STAGE_5C_WINDOWS_SANDBOX.md) | Preserve scoped approvals and fail-closed gates. |
| Development | Planner, staging, patch receipt and review in [draft #7](https://github.com/lukapuka0/AARAN/pull/7) and prerequisites | Add supported workspace and verification profiles incrementally; never turn review into apply authority. |
| Coordination | Versioned GitHub task records and branches | AARAN may eventually consume validated records through an adapter, without inheriting GitHub authority or executing record text. |
| Desktop and research | Early CLI and fixture research | Build desktop task/approval/history UI after the runtime contract stabilizes; keep network access a distinct, gated integration. |

GitHub is coordination storage, not the policy engine for the assistant.
Runtime details stay in `docs/`; this directory records plans, ownership,
evidence and decisions. See [security policy](SECURITY_POLICY.md).
