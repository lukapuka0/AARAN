import subprocess
import sys
from pathlib import Path

from security import PermissionManager
from aaran.domain.models import TaskStatus
from aaran.tasks import TaskManager, TaskRepository
from aaran.models import ModelRequest, ModelRouter, ModelSelectionSettings, ModelRegistry
from aaran.models.contracts import ModelSelectionError
from aaran.models.factory import build_providers
from aaran.codex import AppServerClient, CodexTaskExecutor


class AARANAgent:
    MODES = ("observe", "assist", "autonomous")
    PLAN_FILE = "task_plan.json"

    def __init__(self):
        self.workspace = Path(__file__).parent.resolve()
        self.model_registry = ModelRegistry.from_file(
            self.workspace / "config" / "model_registry.json"
        )
        self.model_providers = build_providers(self.model_registry)
        self.mode = "assist"
        self.approved_task = False
        self.permissions = PermissionManager(mode=self.mode)
        self.model_settings = ModelSelectionSettings()
        self.model_router = ModelRouter(
            self.model_registry,
            self.model_providers,
            self.permissions,
            settings=self.model_settings,
        )
        default_spec = self.model_registry.get_model(self.model_registry.default_model_id)
        self.model = default_spec.model_name
        self._default_model_name = self.model
        self.task_repository = TaskRepository(self.workspace, self.permissions)
        self.task_manager = TaskManager(self.task_repository, agent=self)
        # Fail closed until authentication and actual Windows/Codex sandbox
        # restrictions have been reviewed and explicitly approved.
        self.codex_executor = CodexTaskExecutor(
            AppServerClient(), self.task_manager, self.permissions, self.workspace,
            sandbox_verified=False,
            authentication_approved=False,
        )
        self.max_repair_cycles = 5
        self.max_tool_rounds = 20

        self.messages = [{
            "role": "system",
            "content": f"""
You are AARAN: Another Almost Rational Automated Network.

You are a personal AI assistant that may use configured local or cloud models.
Your workspace is: {self.workspace}

You are the coordinator for an autonomous development assistant.
The user may approve a complete task plan once. During that approved plan,
work independently inside the workspace: inspect files, make targeted edits,
run Python tests, diagnose failures, repair code, and retest.

Rules:
- Use tools for real file operations. Never pretend an operation succeeded.
- File tools stay inside the workspace unless a separate explicit approval is
  granted for a specific outside path.
- Prefer edit_file for small changes to existing files. It requires an
  exact, unique text match. Do not rewrite a whole file for a tiny change.
- Read a file before editing it if you have not already inspected it.
- Do not install software, delete files, change Windows settings, or access
  files outside the workspace without the user's separate permission.
- Python execution is NOT sandboxed: scripts run with this Windows account's
  normal permissions and may technically affect files outside the workspace.
  Only execute code relevant to the approved task.
- Use run_python for short tests and launch_python for long-running GUI apps.
- Run relevant tests after changes, inspect their actual output, and fix
  failures. Never claim tests passed unless their output confirms it.
- If blocked, explain the exact blocker rather than looping pointlessly.
- Report files changed, tests actually run, and any remaining limitations.

Be resourceful, friendly and honest.
"""
        }]

        self.available_functions = {
            "list_files": self.list_files,
            "read_file": self.read_file,
            "write_file": self.write_file,
            "edit_file": self.edit_file,
            "delete_file": self.delete_file,
            "run_python": self.run_python,
            "launch_python": self.launch_python,
        }
        self.tools = list(self.available_functions.values())

    def safe_path(self, filename):
        requested = Path(filename)
        if requested.is_absolute():
            raise PermissionError("Absolute paths are blocked.")
        target = (self.workspace / requested).resolve()
        if not target.is_relative_to(self.workspace):
            raise PermissionError("Access outside workspace blocked.")
        return target

    def _authorize(self, action, target=None, sensitive=False):
        """Delegate every tool and external action decision to one policy."""
        self.permissions.mode = self.mode
        self.permissions.approved_task = self.approved_task
        return self.permissions.authorize(action, target=target, sensitive=sensitive)

    def _requested_path(self, filename):
        requested = Path(filename)
        return requested.resolve() if requested.is_absolute() else (self.workspace / requested).resolve()

    def authorize_cloud_request(self, sensitive=False, target="cloud model request"):
        """Gate sensitive/private cloud disclosure; cloud providers are not yet implemented."""
        self.permissions.mode = self.mode
        self.permissions.approved_task = self.approved_task
        return self.permissions.authorize(
            "cloud_sensitive", target=target, sensitive=sensitive
        )

    def list_files(self, folder: str = ".") -> str:
        """List files and folders inside the AARAN workspace.

        Args:
            folder: Relative folder to inspect.
        """
        target = self._requested_path(folder)
        action = "workspace_list" if self.permissions.is_within(target, self.workspace) else "external_read"
        if not self._authorize(action, target):
            return "Blocked: folder access was not approved."
        if not target.is_dir():
            return "Folder not found."
        entries = sorted(
            (str(item.relative_to(self.workspace)) if self.permissions.is_within(item, self.workspace) else str(item))
            + ("/" if item.is_dir() else "")
            for item in target.iterdir()
        )
        return "\n".join(entries) if entries else "Folder is empty."

    def read_file(self, filename: str) -> str:
        """Read a UTF-8 text file inside the AARAN workspace.

        Args:
            filename: Relative file path.
        """
        target = self._requested_path(filename)
        action = "workspace_read" if self.permissions.is_within(target, self.workspace) else "external_read"
        if not self._authorize(action, target):
            return "Blocked: file access was not approved."
        if not target.is_file():
            return "File not found."
        if target.stat().st_size > 1_000_000:
            return "File is too large (limit 1 MB)."
        try:
            return target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return "Unsupported text encoding."

    def _may_write(self):
        return self._authorize("workspace_write", "workspace file")

    def write_file(self, filename: str, content: str) -> str:
        """Create a new file or replace a file in the AARAN workspace.

        Args:
            filename: Relative file path.
            content: Complete file contents.
        """
        target = self._requested_path(filename)
        action = "workspace_write" if self.permissions.is_within(target, self.workspace) else "external_write"
        if not self._authorize(action, target):
            return "Blocked: file change was not approved."
        if target.exists() and target.is_dir():
            return "Cannot write to a directory."
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        saved = target.read_text(encoding="utf-8")
        if saved != content:
            return "Write verification failed: saved contents did not match."
        return f"Saved and read-back verified: {filename}"

    def edit_file(self, filename: str, old_text: str, new_text: str) -> str:
        """Replace one exact, unique section of an existing workspace file.

        Args:
            filename: Relative file path.
            old_text: Exact existing text to find. Must occur exactly once.
            new_text: Replacement text.
        """
        target = self._requested_path(filename)
        action = "workspace_write" if self.permissions.is_within(target, self.workspace) else "external_write"
        if not self._authorize(action, target):
            return "Blocked: file change was not approved."
        if not target.is_file():
            return "File not found; use write_file only when creating a new file."
        if target.stat().st_size > 1_000_000:
            return "File is too large (limit 1 MB)."
        original = target.read_text(encoding="utf-8")
        occurrences = original.count(old_text)
        if not old_text:
            return "Blocked: old_text cannot be empty."
        if occurrences != 1:
            return (
                f"Edit cancelled: exact text must occur once, but it occurred "
                f"{occurrences} times. Read the file and provide a more precise match."
            )
        updated = original.replace(old_text, new_text, 1)
        target.write_text(updated, encoding="utf-8")
        checked = target.read_text(encoding="utf-8")
        if checked != updated:
            return "Edit verification failed."
        return f"Precise edit saved and read-back verified: {filename}"

    def delete_file(self, filename: str) -> str:
        """Delete a file only after an explicit per-action approval."""
        target = self._requested_path(filename)
        self.permissions.mode = self.mode
        self.permissions.approved_task = self.approved_task
        if not self.permissions.authorize_path(target, self.workspace, "delete"):
            return "Blocked: deletion was not approved."
        if not target.is_file():
            return "File not found."
        target.unlink()
        return f"Deleted: {filename}"

    def run_python(self, filename: str, timeout_seconds: int = 120) -> str:
        """Run a short Python test/script; approved plans do not prompt again.

        Args:
            filename: Relative Python file path.
            timeout_seconds: Maximum run time, from 1 to 600 seconds.
        """
        target = self._requested_path(filename)
        if not self._authorize("execute_python", target):
            return "Blocked: program execution was not approved or is disabled in Observe mode."
        if not self.permissions.is_within(target, self.workspace):
            return "Blocked: Python execution is limited to the workspace."
        if not target.is_file() or target.suffix.lower() != ".py":
            return "Only existing Python files can be executed."
        print("\nWARNING: Python runs with your normal Windows user permissions; it is not sandboxed.")
        timeout_seconds = max(1, min(int(timeout_seconds), 600))
        try:
            result = subprocess.run(
                [sys.executable, str(target)],
                cwd=str(self.workspace),
                capture_output=True,
                text=True,
                timeout=timeout_seconds
            )
            return (
                f"Exit code: {result.returncode}\n"
                f"Standard output:\n{result.stdout}\n"
                f"Standard error:\n{result.stderr}"
            )
        except subprocess.TimeoutExpired as error:
            stdout = error.stdout or ""
            stderr = error.stderr or ""
            if isinstance(stdout, bytes):
                stdout = stdout.decode(errors="replace")
            if isinstance(stderr, bytes):
                stderr = stderr.decode(errors="replace")
            return (
                f"TIMEOUT after {timeout_seconds}s. Process was stopped.\n"
                f"Partial output:\n{stdout}\nPartial errors:\n{stderr}"
            )
        except Exception as error:
            return f"Execution error: {error}"

    def launch_python(self, filename: str) -> str:
        """Launch a long-running Python desktop app without waiting for it to exit.

        Args:
            filename: Relative Python file path inside the workspace.
        """
        target = self._requested_path(filename)
        if not self._authorize("launch_python", target):
            return "Blocked: program launch was not approved or is disabled in Observe mode."
        if not self.permissions.is_within(target, self.workspace):
            return "Blocked: Python launches are limited to the workspace."
        if not target.is_file() or target.suffix.lower() != ".py":
            return "Only existing Python files can be launched."
        print("\nWARNING: this app runs with your normal Windows user permissions; it is not sandboxed.")
        log_path = self.workspace / "aaran_process.log"
        try:
            with log_path.open("a", encoding="utf-8") as log:
                flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
                process = subprocess.Popen(
                    [sys.executable, str(target)],
                    cwd=str(self.workspace),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=flags
                )
            return (
                f"Launched {filename} as process ID {process.pid}. "
                f"Output is being recorded in {log_path.name}. "
                "The process runs independently; check the app and log to verify it."
            )
        except Exception as error:
            return f"Launch error: {error}"

    def _request_model(self, messages, task_type, capabilities, tools=None, json_mode=False, max_output_tokens=1024):
        """Route one model request through the provider-neutral model system."""
        override = self.model if self.model != self._default_model_name else None
        request = ModelRequest(
            messages=list(messages),
            task_type=task_type,
            required_capabilities=frozenset(capabilities),
            model_override=override,
            json_mode=json_mode,
            sensitive=True,
            timeout_seconds=60,
            max_output_tokens=max_output_tokens,
            tools=list(tools or []),
        )
        return self.model_router.complete(request)

    @staticmethod
    def _plain_conversation(messages):
        """Drop tool protocol artifacts when a text-only provider is selected."""
        plain = []
        for message in messages:
            if isinstance(message, dict):
                role = message.get("role", "user")
                content = message.get("content", "")
                calls = message.get("tool_calls")
            else:
                role = getattr(message, "role", "user")
                content = getattr(message, "content", "")
                calls = getattr(message, "tool_calls", None)
            if role not in {"system", "developer", "user", "assistant"}:
                continue
            if calls and not content:
                continue
            if isinstance(content, str):
                plain.append({"role": role, "content": content})
        return plain

    def _call_model_with_tools(self, messages, max_rounds=None):
        """Run a bounded tool loop using a model with tool-call capability."""
        activity = []
        if max_rounds is None:
            max_rounds = self.max_tool_rounds
        for _ in range(max_rounds):
            response = self._request_model(
                messages,
                task_type="agent_tool_use",
                capabilities={"chat", "tool_calling"},
                tools=self.tools,
            )
            assistant_message = response.raw_message or {
                "role": "assistant", "content": response.text
            }
            messages.append(assistant_message)
            calls = response.tool_calls
            if not calls:
                return response.text or "(No text response.)", activity

            for call in calls:
                name = call.name
                arguments = call.arguments or {}
                function = self.available_functions.get(name)
                if function is None:
                    result = "Unknown tool."
                else:
                    try:
                        result = function(**arguments)
                    except Exception as error:
                        result = f"Tool error: {error}"
                result_text = str(result)
                activity.append((name, result_text))
                print(f"\n[AARAN tool: {name}]\n{result_text}")
                messages.append({
                    "role": "tool",
                    "tool_name": name,
                    "content": result_text
                })
        return "Stopped: tool-call limit reached for this request.", activity

    def chat(self, user_input):
        self.messages.append({"role": "user", "content": user_input})
        manually_selected = (
            self.model_settings.selection_mode == "manual"
            and self.model_settings.selected_model_id
        )
        selected = self.model_registry.get_model(self.model_settings.selected_model_id) if manually_selected else None
        plain_cloud_chat = bool(
            selected and not self.model_registry.providers[selected.provider_id].local
        ) or (self.model_settings.cloud_enabled and not self.model_settings.local_only)
        if plain_cloud_chat:
            response = self._request_model(
                self._plain_conversation(self.messages),
                task_type="general_chat",
                capabilities={"chat"},
            )
            self.messages.append({"role": "assistant", "content": response.text})
            return response.text or "(No text response.)"
        answer, _ = self._call_model_with_tools(self.messages)
        return answer

    def create_task_plan(self, goal):
        print("\nAARAN is planning your task...\n")
        response = self._request_model(
            messages=[
                {
                    "role": "system",
                    "content": """
Create a practical plan for the user's goal.
Return JSON only:
{
  "goal": "short description",
  "steps": ["step one", "step two"]
}
Use 2 to 12 clear steps. Do not execute anything.
Do not include installing software unless the user specifically asked
for an installation. Prefer built-in tools and existing dependencies.
"""
                },
                {"role": "user", "content": goal}
            ],
            task_type="planning",
            capabilities={"chat", "json_output"},
            json_mode=True,
            max_output_tokens=1200,
        )
        return self.task_manager.create_from_response(
            goal, response.text
        )

    def save_plan(self, plan):
        return self.task_manager.save_plan(plan)

    def load_plan(self):
        return self.task_manager.load_plan()

    def show_plan(self, plan):
        self.task_manager.show_plan(plan)

    def execute_plan(self):
        if self.mode == "observe":
            print("AARAN: Observe mode cannot execute or change task state.")
            return
        plan = self.load_plan()
        if not plan:
            print("AARAN: No valid task_plan.json was found. Create a plan first.")
            return

        self.show_plan(plan)
        if plan.get("status") == "completed":
            print("\nAARAN: This plan is already marked completed.")
            return

        print(
            "\nOne approval grants AARAN permission to work through this "
            "whole plan without repeated prompts."
        )
        print(
            "It includes reading/writing files in this workspace and running "
            "task-related Python tests/apps. Python is not sandboxed and runs "
            "with your normal Windows permissions. Software installation, "
            "deletion, Windows settings, and file access outside this folder "
            "remain outside this approval."
        )
        approval = input("Type APPROVE to start this plan: ").strip()
        if approval != "APPROVE":
            print("AARAN: Plan not approved. No steps were started.")
            return

        self.approved_task = True
        self.permissions.approved_task = True

        try:
            if not self.task_manager.record_approval(approved=True):
                print("AARAN: Could not record task approval; no steps were started.")
                return
            plan["status"] = "in_progress"
            self.save_plan(plan)
            for step in plan["steps"]:
                if step["status"] == "completed":
                    continue

                print("\n" + "=" * 55)
                print(
                    f"STEP {step['number']} OF {len(plan['steps'])}: "
                    f"{step['description']}"
                )
                print("=" * 55)
                step["status"] = "in_progress"
                self.save_plan(plan)

                task_messages = [
                    {
                        "role": "system",
                        "content": f"""
You are AARAN carrying out one step of a task the user approved in full.
The user's overall goal is: {plan.get('goal')}
The current step is: {step['description']}

Workspace: {self.workspace}

Use the available tools to do the work.
You may read, create and edit files inside the workspace. Access outside it
requires a separate explicit approval for the specific path and action.
Prefer precise edit_file changes for small modifications.
You may run task-related Python tests with run_python and launch GUI apps
with launch_python without asking again: the user approved the complete plan.
Do not install software, delete files, change Windows settings, or access
outside files. Python code is not sandboxed, so execute only code relevant
to the approved task.
Inspect existing project files before changing them.
Work independently; do not ask the user to continue between steps.
Report actual tool results and do not claim tests passed without evidence.
"""
                    },
                    {
                        "role": "user",
                        "content": (
                            f"Carry out this step: {step['description']}\n"
                            "Work only on this step, and use tools as needed."
                        )
                    }
                ]

                answer, activity = self._call_model_with_tools(task_messages)
                print("\nAARAN's step report:\n", answer)

                errors = [
                    result for _, result in activity
                    if result.startswith("Tool error:")
                    or result.startswith("Blocked:")
                    or "verification failed" in result.lower()
                ]
                step["status"] = "attempted" if not errors else "needs_attention"
                step["notes"] = answer[:2000]
                self.save_plan(plan)

                if errors:
                    print(
                        "\nAARAN recorded a tool problem and will attempt "
                        "to diagnose it during the autonomous review phase."
                    )

                if step["status"] == "attempted":
                    print(
                        "\\nStep work has been attempted. "
                        "Continuing automatically under the task approval."
                    )

            verification_complete = False
            for cycle in range(1, self.max_repair_cycles + 1):
                print(f"\nAUTONOMOUS REVIEW {cycle}/{self.max_repair_cycles}")
                review_messages = [
                    {
                        "role": "system",
                        "content": f'''
You are AARAN's verification and repair phase.
Overall goal: {plan.get('goal')}
Workspace: {self.workspace}

Inspect the actual project files and compare the implementation with the goal.
Run relevant automated tests using run_python. If tests or requirements fail,
diagnose the cause, make targeted fixes, and rerun tests. Use workspace tools.
Do not install software, delete files, change Windows settings or access files
outside the workspace. Python is not sandboxed; execute only task-related code.
Do not claim tests passed unless you saw exit code 0 and meaningful test output.
If complete and relevant tests pass, begin your final response exactly:
VERIFIED_COMPLETE
If work remains, begin exactly: NEEDS_WORK
If genuinely blocked, begin exactly: BLOCKED
'''
                    },
                    {
                        "role": "user",
                        "content": (
                            f"Review and finish this project: {plan.get('goal')}. "
                            "Inspect, test and repair it now. "
                            f"Previous review notes: {plan.get('verification', [])[-1]['report'] if plan.get('verification') else 'None'}"
                        )
                    }
                ]
                review_answer, review_activity = self._call_model_with_tools(
                    review_messages, max_rounds=self.max_tool_rounds
                )
                print("\nAARAN verification report:\n", review_answer)
                plan.setdefault("verification", []).append({
                    "cycle": cycle,
                    "report": review_answer[:3000],
                    "tools": [
                        {"name": name, "result": result[:1500]}
                        for name, result in review_activity
                    ]
                })
                successful_test_run = any(
                    name == "run_python" and result.startswith("Exit code: 0")
                    for name, result in review_activity
                )
                if (
                    review_answer.strip().startswith("VERIFIED_COMPLETE")
                    and successful_test_run
                ):
                    verification_complete = True
                    for completed_step in plan["steps"]:
                        completed_step["status"] = "completed"
                    break
                if review_answer.strip().startswith("VERIFIED_COMPLETE"):
                    print(
                        "AARAN claimed completion but no successful Python test "
                        "run was recorded; another review pass is required."
                    )
                if review_answer.strip().startswith("BLOCKED"):
                    break
                self.save_plan(plan)

            plan["status"] = "completed" if verification_complete else "awaiting_review"
            self.save_plan(plan)
            result_status = (
                TaskStatus.COMPLETED if verification_complete else TaskStatus.PAUSED
            )
            result_summary = (
                "Task completed and passed the configured review checks."
                if verification_complete
                else "Task execution stopped awaiting review or recovery."
            )
            self.task_manager.record_result(
                result_status,
                result_summary,
                evidence=plan.get("verification", []),
            )
            if verification_complete:
                print("\nAARAN reports the goal and verification checks complete.")
            else:
                print(
                    "\nAARAN reached the review limit or a blocker. "
                    "The plan remains awaiting_review; inspect verification notes."
                )
            self.show_plan(plan)
        except Exception as error:
            plan["status"] = "failed"
            self.save_plan(plan)
            try:
                self.task_manager.record_result(
                    TaskStatus.FAILED,
                    f"Task execution failed: {error}",
                    evidence=plan.get("verification", []),
                )
            except Exception as persistence_error:
                print("AARAN: Could not persist the task failure:", persistence_error)
            raise
        finally:
            self.approved_task = False
            self.permissions.approved_task = False

    def show_help(self):
        print("""
AARAN COMMANDS

plan: [task]   Create a task plan. Does not execute it.
approve        Approve the saved plan once; run all its steps.
show plan      Display the saved task plan and its progress.
resume tasks   List unfinished tasks recovered from persistent storage.
resume <id>    Prepare an unfinished task; inspect it and type approve to resume.
mode observe  Read and plan only; no edits or execution.
mode assist   Normal chat; ask before file changes.
mode autonomous
               Work independently inside approved boundaries. Workspace edits
               are automatic; execution and high-risk actions require approval.
models         List configured model/provider capabilities and availability.
codex status   Show Codex availability and its current safety gates.
codex task ... Delegate a coding task to Codex (disabled until separately approved).
codex cancel ID Interrupt a running Codex task from an integration client.
model auto     Return to automatic local-first routing.
model use ID   Manually select a configured model.
model enable ID on|off
               Enable or disable one configured model.
model cloud on|off
               Allow or disallow cloud routing. Sensitive requests still ask.
model local-only on|off
               Restrict routing to local providers.
model provider ID on|off
               Enable or disable a configured provider for this session.
model prefer ID
               Prefer a provider during automatic routing.
model budget USD|off
               Set or clear this session's estimated cloud spend limit.
model usage    Show this session's model calls, estimated costs and errors.
help           Show these commands.
exit           Shut down AARAN.

Other messages are normal chat.
""")

    def show_models(self):
        print("\nMODEL REGISTRY")
        for model in self.model_registry.models.values():
            provider = self.model_registry.providers[model.provider_id]
            adapter = self.model_providers.get(model.provider_id)
            available = bool(model.available and adapter and adapter.is_available(model))
            place = "local" if provider.local else "cloud"
            cost = (
                "unknown"
                if model.input_cost_per_million is None or model.output_cost_per_million is None
                else f"${model.input_cost_per_million:g}/${model.output_cost_per_million:g} per 1M in/out"
            )
            print(
                f"{model.model_id}: {model.provider_id}/{model.model_name} "
                f"[{place}, provider={'on' if provider.enabled else 'off'}, "
                f"model={'on' if model.enabled else 'off'}, "
                f"available={'yes' if available else 'no'}, context={model.context_limit or 'unknown'}, cost={cost}]"
            )
            print("  capabilities:", ", ".join(sorted(model.capabilities)))
        print(
            "Routing:", self.model_settings.selection_mode,
            "local-only=" + str(self.model_settings.local_only),
            "cloud-enabled=" + str(self.model_settings.cloud_enabled),
            "selected=" + str(self.model_settings.selected_model_id or "automatic"),
        )

    def configure_model(self, command):
        parts = command.split()
        if len(parts) == 1 or (len(parts) == 2 and parts[1] == "status"):
            self.show_models()
            return
        if len(parts) == 2 and parts[1] == "usage":
            total = self.model_router.usage.cost_total()
            print(f"\nModel usage this session (estimated total: ${total:.6f})")
            for record in self.model_router.usage.records:
                cost = "unknown" if record.estimated_cost_usd is None else f"${record.estimated_cost_usd:.6f}"
                detail = f" {record.input_tokens or '?'} in / {record.output_tokens or '?'} out tokens; {cost}"
                if record.error:
                    detail += f"; {record.error}"
                print(f"{record.timestamp} {record.provider_id}/{record.model_id}: {record.outcome};{detail}")
            return
        if parts[1] == "auto":
            self.model_settings.selection_mode = "automatic"
            self.model_settings.selected_model_id = None
            self.model = self._default_model_name
            return "AARAN model routing set to automatic local-first mode."
        if parts[1] == "use" and len(parts) >= 3:
            spec = self.model_registry.get_model(" ".join(parts[2:]))
            if spec is None:
                return "Unknown model. Use 'models' to list configured model IDs."
            provider = self.model_registry.providers[spec.provider_id]
            if not provider.enabled or not spec.enabled:
                return "That model or provider is disabled. Enable it with 'model provider <id> on' first."
            self.model_settings.selection_mode = "manual"
            self.model_settings.selected_model_id = spec.model_id
            if not provider.local:
                self.model_settings.local_only = False
                self.model_settings.cloud_enabled = True
            self.model = spec.model_name
            return f"AARAN model manually selected: {spec.model_id}. Sensitive cloud requests require approval."
        if parts[1] == "enable" and len(parts) >= 4 and parts[-1] in {"on", "off"}:
            model_id = " ".join(parts[2:-1])
            try:
                self.model_registry.set_model_enabled(model_id, parts[-1] == "on")
            except KeyError:
                return "Unknown model. Use 'models' to list configured model IDs."
            return f"Model {model_id} {parts[-1]} for this session."
        if parts[1] == "cloud" and len(parts) == 3 and parts[2] in {"on", "off"}:
            self.model_settings.cloud_enabled = parts[2] == "on"
            self.model_settings.local_only = parts[2] == "off"
            if parts[2] == "off" and self.model_settings.selection_mode == "manual":
                selected = self.model_registry.get_model(self.model_settings.selected_model_id)
                if selected and not self.model_registry.providers[selected.provider_id].local:
                    self.model_settings.selection_mode = "automatic"
                    self.model_settings.selected_model_id = None
                    self.model = self._default_model_name
            return f"Cloud model routing {parts[2]}."
        if parts[1] == "local-only" and len(parts) == 3 and parts[2] in {"on", "off"}:
            self.model_settings.local_only = parts[2] == "on"
            if parts[2] == "on":
                self.model_settings.cloud_enabled = False
            else:
                self.model_settings.cloud_enabled = True
            return f"Local-only routing {parts[2]}."
        if parts[1] == "provider" and len(parts) == 4 and parts[3] in {"on", "off"}:
            try:
                self.model_registry.set_provider_enabled(parts[2], parts[3] == "on")
            except KeyError:
                return "Unknown provider. Use 'models' to list configured providers."
            return f"Provider {parts[2]} {parts[3]} for this session."
        if parts[1] == "prefer" and len(parts) == 3:
            if parts[2] not in self.model_registry.providers:
                return "Unknown provider. Use 'models' to list configured providers."
            self.model_settings.preferred_provider = parts[2]
            return f"Automatic routing will prefer {parts[2]} when otherwise suitable."
        if parts[1] == "budget" and len(parts) == 3:
            if parts[2].lower() == "off":
                self.model_settings.max_session_cost_usd = None
                return "Session model-cost limit cleared."
            try:
                amount = float(parts[2])
            except ValueError:
                return "Provide a non-negative USD amount, for example 'model budget 1.50', or 'off'."
            if amount < 0:
                return "The session model-cost limit cannot be negative."
            self.model_settings.max_session_cost_usd = amount
            return f"Estimated cloud model-cost limit set to ${amount:.2f} for this session."
        return "Use 'model auto', 'model use <id>', 'model enable <id> on|off', 'model cloud on|off', 'model local-only on|off', 'model provider <id> on|off', 'model prefer <provider>', 'model budget USD|off', or 'model usage'."

    def set_mode(self, mode):
        if mode not in self.MODES:
            print("AARAN: Choose observe, assist, or autonomous.")
            return
        self.mode = mode
        self.permissions.mode = mode
        print("AARAN mode set to:", self.mode)
        if mode == "autonomous":
            print(
                "Workspace file changes and task-related Python execution "
                "are automatic during an approved plan. Python is not sandboxed."
            )


def main():
    aaran = AARANAgent()

    print("=" * 48)
    print(" AARAN - Another Almost Rational")
    print(" Automated Network")
    print("=" * 48)
    print("Model:", aaran.model)
    print("Mode:", aaran.mode)
    print("Workspace:", aaran.workspace)
    print("\nAARAN is online.")
    aaran.show_help()
    try:
        unfinished = aaran.task_manager.recover_unfinished()
        if unfinished:
            print("\nUnfinished tasks recovered:")
            for task in unfinished:
                print(f"- {task.task_id} [{task.status.value}] {task.goal}")
            print("Use 'resume tasks' to review the list, then 'resume <id>' to prepare one safely.")
    except (OSError, ValueError, PermissionError) as error:
        print("AARAN: Could not recover saved tasks:", error)

    while True:
        try:
            user_input = input("\nYou: ").strip()
            lowered = user_input.lower()

            if lowered == "exit":
                print("AARAN: Until next time.")
                break
            if not user_input:
                continue
            if lowered == "help":
                aaran.show_help()
                continue
            if lowered == "models":
                aaran.show_models()
                continue
            if lowered == "codex status":
                executable = aaran.codex_executor.client.executable
                print("AARAN Codex App Server:", executable or "not found on PATH")
                print("Authentication authorized:", aaran.codex_executor.authentication_approved)
                print("Windows/Codex sandbox verified:", aaran.codex_executor.sandbox_verified)
                continue
            if lowered.startswith("codex task "):
                goal = user_input[len("codex task "):].strip()
                if not goal:
                    print("AARAN: Provide a coding task after 'codex task'.")
                else:
                    try:
                        result = aaran.codex_executor.submit_task(
                            goal,
                            on_event=lambda event: print("Codex:", event.get("method", "event")),
                        )
                        print("AARAN: Codex task", result.task_id, result.status.value, result.result.summary)
                    except (PermissionError, OSError, RuntimeError, TimeoutError) as error:
                        print("AARAN: Codex task was not run:", error)
                continue
            if lowered.startswith("codex cancel "):
                task_id = user_input[len("codex cancel "):].strip()
                print("AARAN:", "The console task handler is synchronous; cancel Codex through an active integration client." if aaran.codex_executor.cancel(task_id) else "No active task was interrupted.")
                continue
            if lowered == "model" or lowered.startswith("model "):
                result = aaran.configure_model(user_input)
                if result:
                    print("AARAN:", result)
                continue
            if lowered == "approve":
                aaran.execute_plan()
                continue
            if lowered == "show plan":
                plan = aaran.load_plan()
                if plan:
                    aaran.show_plan(plan)
                else:
                    print("AARAN: No valid saved plan found.")
                continue
            if lowered == "resume tasks":
                try:
                    unfinished = aaran.task_manager.recover_unfinished()
                    if not unfinished:
                        print("AARAN: No unfinished tasks were found.")
                    else:
                        for task in unfinished:
                            print(f"{task.task_id} [{task.status.value}] {task.goal}")
                except (OSError, ValueError, PermissionError) as error:
                    print("AARAN: Could not list unfinished tasks:", error)
                continue
            if lowered.startswith("resume "):
                task_id = user_input[7:].strip()
                if not task_id:
                    print("Provide a task id. Use 'resume tasks' to see unfinished tasks.")
                else:
                    print("\nAARAN:", aaran.task_manager.resume_task(task_id))
                continue
            if lowered.startswith("mode "):
                aaran.set_mode(lowered[5:].strip())
                continue
            if lowered.startswith("plan:"):
                goal = user_input[5:].strip()
                if not goal:
                    print("Please describe the task you want planned.")
                else:
                    print("\nAARAN:", aaran.create_task_plan(goal))
                continue

            print("\nAARAN:", aaran.chat(user_input))

        except KeyboardInterrupt:
            print("\nAARAN: Shutting down.")
            break
        except Exception as error:
            print("\nAARAN error:", error)


if __name__ == "__main__":
    main()
