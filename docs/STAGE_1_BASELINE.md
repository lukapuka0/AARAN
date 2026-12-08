# AARAN Stage 1 baseline

Baseline recorded 2026-12-08 (Australia/Brisbane). This document describes the
existing implementation; it does not change runtime behavior.

## Startup paths

- `aaran.bat` changes to the project directory and invokes the pinned Python
  3.14 executable at `C:\Users\rodin\AppData\Local\Programs\Python\Python314\python.exe`
  with `agent.py`.
- `agent.py` is the current full CLI entry point. Its command loop supports
  chat, `help`, `plan: ...`, `approve`, `show plan`, `mode ...`, and `exit`.
- `main.py` is a separate, older minimal Ollama chat loop using the same
  `qwen3.5:9b` model. It remains independently runnable with Python.
- `calculator.py` runs a Tkinter calculator. `run_tests.py` exercises its
  arithmetic evaluator without opening the GUI.

## Model and local connection

The active agent uses the Python `ollama` package and model `qwen3.5:9b`.
During baseline inspection, `ollama.Client().list()` returned that model and
a real one-turn `ollama.chat()` request returned the requested response. This
confirms the local service, SDK, model availability, and basic generation path
at the time of the baseline; it does not test tool calling or long-running
task execution.

## Modes and permission behavior

- `observe` blocks writes, Python execution, and app launches.
- `assist` prompts before writes. Python execution and app launches require
  separate typed approvals. An approved task bypasses those prompts for the
  task run.
- `autonomous` is the default in `AARANAgent.__init__`; it allows writes,
  execution, and launches without per-action prompts. A task plan still asks
  for `APPROVE` before plan execution.
- The help text says autonomous mode is “not enabled yet,” which conflicts
  with the implemented default and permissions. This discrepancy is preserved
  for the baseline; resolving it is a later behavior/security decision.
- `safe_path` rejects absolute and resolved out-of-workspace paths for the
  built-in file and execution tools. Python subprocesses themselves run with
  the Windows account's normal permissions and are not sandboxed.

## Task planning and execution

`plan: ...` asks Ollama for JSON with 2–12 steps, stores the plan in
`task_plan.json`, and marks it `awaiting_approval`. `approve` prompts for a
single `APPROVE`, then records progress step by step. After execution it runs
up to five review/repair cycles, and only marks the plan completed when the
review begins with `VERIFIED_COMPLETE` and recorded tool activity includes a
successful Python run. The existing task file is a calculator project plan;
its final two steps remain pending and its overall status is
`awaiting_test_execution`. The plan executor was inspected but not invoked in
baseline checks because it can edit files and launch programs.

## Existing functionality and verification

- Ollama chat and model listing: verified live.
- Calculator AST evaluator: all 18 checks in `run_tests.py` passed.
- `check_syntax.py`: passed.
- `compileall` for existing top-level Python files: passed.
- Tkinter GUI launch and visual interaction: not exercised.
- Agent tool-calling loop, task planning generation, and approved plan
  execution: not exercised end to end.

## Migration note

`agent.py` currently combines CLI, prompt construction, Ollama calls, tool
dispatch, path checks, permission prompts, plan persistence, execution, and
review. `calculator.py` combines a useful restricted AST evaluator with the
Tkinter GUI and an embedded test runner. `task_plan.json` is the only observed
task state store. No provider registry, cloud provider, specialist agents,
durable recovery store, computer control, voice service, or unified desktop
shell exists in the inspected project.

The active launch commands and behavior should remain available through
compatibility entry points while those responsibilities are extracted. Future
tool and provider actions should be routed through a central security layer;
that layer does not yet exist in the baseline.
