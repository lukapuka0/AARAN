# Stage 3: task domain and persistence

## Structure

- `aaran/domain/models.py` defines `Task`, `TaskStep`, `Approval`, `TaskResult`,
  and explicit task/step status enums.
- `aaran/tasks/manager.py` owns task planning response validation, plan display,
  compatibility conversion, task approvals/results, recovery, and resume
  preparation.
- `aaran/tasks/repository.py` owns permission-gated task reads/writes,
  per-task JSON records, migration from `task_plan.json`, and recovery scans.
- `agent.py` remains the command entry point and model/tool execution adapter.
  Its existing task-plan methods now delegate to `TaskManager`; the current
  execution and independent review loop remain in place.

## Persistence and compatibility

Task records are stored under `data/tasks/<task_id>.json`. The current task is
also projected into `task_plan.json` so existing plan tooling and AARAN
commands remain compatible. The projection can represent only one active
plan; the per-task records preserve prior plans when a different task becomes
the active projection.

Loading a legacy plan is read-only. Legacy statuses are normalized to the
domain states (`in_progress` to `running`, `awaiting_review` to `paused`, and
`awaiting_test_execution` to `awaiting_approval`). The original status and
unknown metadata are retained, and every migrated record stores the complete
original legacy payload in `legacy_original`. String-form legacy steps and
`complete` step statuses are normalized without dropping their descriptions,
notes, or other fields. The original file is archived as a task record before
the compatibility projection is changed for a different task.

All repository file operations ask the Stage 2 `PermissionManager`. Atomic
JSON writes use a temporary file in the authorized destination directory. If
an atomic write fails, its temporary file is retained for diagnosis instead
of being silently deleted.

## Restart recovery

At startup AARAN lists unfinished tasks without changing them. `resume tasks`
lists them again. `resume <task_id>` prepares a task as `awaiting_approval`,
records a pending resume request, displays its plan, and requires the existing
`approve` command before execution. Completed tasks are excluded from recovery.
Pending, awaiting approval, running, paused, and failed tasks are recoverable.

## Limitations

- The existing executor still runs in `agent.py`; task state and persistence
  are separated, while model/tool execution remains coupled to the agent.
- Only the current active plan is mirrored to `task_plan.json`; consumers that
  need multiple task histories must read the new repository records.
- Resuming a task retries every step not marked completed. An interrupted
  `in_progress` step may have partially performed side effects; inspect the
  task before approving resume. There is no per-tool idempotency or rollback.
- A failure to write the compatibility projection after the task record was
  saved can leave the two representations temporarily out of sync. The
  per-task record is retained as the durable copy and recovery still scans it.
- No live Ollama planning or user-approved task execution was used for the
  persistence tests. The existing execution/review flow was tested with
  mocked model responses and tool activity.
