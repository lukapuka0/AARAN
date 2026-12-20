"""Opt-in development pilot. Only a fresh synthetic text project is in scope."""

import argparse
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import tempfile

from aaran.agents.local import LocalModelAgent
from aaran.agents.registry import AgentAdapterRegistry
from aaran.models import ModelRegistry, ModelResponse, ModelRouter, ModelSelectionSettings, ModelSpec, ModelToolCall
from aaran.models.contracts import ModelError, ModelSelectionError, ProviderCapabilities
from aaran.models.registry import ProviderSpec
from aaran.tasks import AgentTaskOrchestrator, PlanCoordinator, PlanningService, TaskManager, TaskOrchestrationError
from aaran.tasks import TaskRepository, TaskStoreError
from aaran.tasks.development import DevelopmentWorkflow
from aaran.tasks.planning import StructuredResponseError
from aaran.tasks.staged_verification import StagedPatchVerifier, StagedVerificationError
from aaran.tasks.trusted_checks import ExactTextPatchCheck
from security import PermissionManager, serialized_input


_CAPABILITIES = frozenset({"chat", "json_output", "tool_calling"})
_MARKER = "AARAN offline development pilot v1"
_OLLAMA_LOOPBACK = "http://127.0.0.1:11434"


@dataclass(frozen=True)
class _FixtureProfile:
    name: str
    policy: str
    changes: tuple[tuple[str, str, str], ...]

    @property
    def files(self):
        return tuple(name for name, _, _ in self.changes)

    def compile_check(self):
        return ExactTextPatchCheck(tuple(
            (name, before.encode("ascii"), after.encode("ascii"))
            for name, before, after in self.changes
        ))

    @property
    def expected_patch(self):
        return self.compile_check().expected_bytes

    @property
    def check_id(self):
        return f"fixture-{self.name}-v1"

    @property
    def marker(self):
        return _MARKER + ("\n" if self.name == "message" else f":{self.name}\n")


_SINGLE = _FixtureProfile(
    "message", "Change only message.txt from 'original' to 'ready' with a final newline.",
    (("message.txt", "original\n", "ready\n"),),
)
_PAIRED = _FixtureProfile(
    "paired", "Update only message.txt (original to ready) and status.txt (pending to checked). "
    "Both files must end in a newline.",
    (("message.txt", "original\n", "ready\n"), ("status.txt", "pending\n", "checked\n")),
)
_PROFILES = {profile.name: profile for profile in (_SINGLE, _PAIRED)}


class _ScriptedProvider:
    capabilities = ProviderCapabilities(_CAPABILITIES)

    def __init__(self, profile=_SINGLE):
        self.profile = profile
        self.attempt = 0
        self.wrote = False

    def is_available(self, _model):
        return True

    def generate(self, model, request):
        pid, mid = model.provider_id, model.model_id
        if request.task_type == "planning":
            self.attempt += 1
            self.wrote = False
            return ModelResponse(json.dumps({
                "objective": json.loads(request.messages[-1]["content"])["objective"],
                "tasks": [{
                    "task_id": "message", "description": self.profile.policy,
                    "required_agent_capabilities": ["coding"],
                    "expected_deliverables": list(self.profile.files), "completion_criteria": [self.profile.policy],
                }],
            }), pid, mid)
        if request.task_type == "review":
            return ModelResponse(json.dumps({
                "overall_status": "complete", "findings": ["Scripted review: the static fixture check passed."],
            }), pid, mid)
        if request.task_type != "agent_tool_use":
            raise ValueError("Unexpected task type in the offline pilot.")
        if not self.wrote:
            self.wrote = True
            calls = [
                ModelToolCall("write_file", {"path": name, "content": after})
                for name, _, after in self.profile.changes
            ]
            if self.attempt == 1:
                if len(calls) > 1:
                    calls.pop()  # Incomplete multi-file candidate must not pass.
                else:
                    calls[0] = ModelToolCall("write_file", {"path": "message.txt", "content": "not ready\n"})
            return ModelResponse("", pid, mid, tool_calls=calls)
        return ModelResponse(json.dumps({
            "status": "completed", "summary": "Updated a staged text fixture.",
            "needs_approval": [], "unsupported_operations": [],
        }), pid, mid)


def _router(provider, model_name, permissions):
    route = ProviderSpec("pilot", "injected", enabled=True, local=True)
    model = ModelSpec("pilot", route.provider_id, model_name, _CAPABILITIES)
    return ModelRouter(
        ModelRegistry([route], [model]), {route.provider_id: provider}, permissions,
        ModelSelectionSettings(local_only=True, cloud_enabled=False),
    )


class _LocalOllamaPreflightError(ValueError):
    """A safe, fixed diagnostic about the pilot's local provider."""


def _ollama_metadata(path):
    import httpx

    try:
        response = httpx.get(
            _OLLAMA_LOOPBACK + path, timeout=3.0, trust_env=False,
            follow_redirects=False,
        )
        response.raise_for_status()
        return response.json()
    except httpx.TimeoutException:
        raise _LocalOllamaPreflightError("Ollama's loopback service timed out.") from None
    except httpx.ConnectError:
        raise _LocalOllamaPreflightError("Could not connect to Ollama on this computer.") from None
    except (httpx.HTTPError, ValueError):
        raise _LocalOllamaPreflightError("Ollama did not return usable local service metadata.") from None


def _require_offline_server():
    payload = _ollama_metadata("/api/status")
    cloud = payload.get("cloud") if isinstance(payload, dict) else None
    if not isinstance(cloud, dict) or cloud.get("disabled") is not True:
        raise _LocalOllamaPreflightError("Ollama must report cloud features disabled.")


def _check_local_ollama(model_name):
    if not model_name or model_name != model_name.strip():
        raise _LocalOllamaPreflightError("Supply the exact installed Ollama model tag.")
    if os.environ.get("OLLAMA_API_KEY"):
        raise _LocalOllamaPreflightError("Use the local-only pilot without an Ollama API key.")
    _require_offline_server()
    payload = _ollama_metadata("/api/tags")
    installed = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(installed, list):
        raise _LocalOllamaPreflightError("Ollama did not return an installed model list.")
    if not any(isinstance(item, dict) and model_name == (item.get("model") or item.get("name"))
               for item in installed):
        raise _LocalOllamaPreflightError("That exact model tag is not installed. No model was downloaded.")


def _ollama_provider(model_name):
    from aaran.models.providers import OllamaProvider
    from ollama import Client

    _check_local_ollama(model_name)

    class _OfflineOllama(OllamaProvider):
        def generate(self, model_spec, request):
            _require_offline_server()
            return super().generate(model_spec, request)

    return _OfflineOllama(client=Client(
        host=_OLLAMA_LOOPBACK, timeout=60.0, trust_env=False, follow_redirects=False,
    ))


def _layout(root):
    return root / "project", root / "agent-workspaces", root / "state"


def _state_manager(state):
    # Only private application bookkeeping in this dedicated run directory.
    # The agent cannot access this manager or write to task history.
    state_permissions = PermissionManager(mode="autonomous")
    return TaskManager(TaskRepository(state), permission_manager=state_permissions,
                       authorization_root=state, legacy_projection=False)


def _history(root):
    manager = _state_manager(_layout(root)[2])
    records = []
    for record in manager.list_tasks():
        progress = record.metadata.get(DevelopmentWorkflow.KEY)
        if not isinstance(progress, dict) or not isinstance(record.metadata.get("implementation_plan"), dict):
            continue
        records.append({
            "plan_id": record.task_id,
            "plan_state": record.metadata.get("plan_state"),
            "corrects": progress.get("corrects"),
            "correction_plan_id": progress.get("correction_plan_id"),
        })
    return records


def _compose(root, provider, model_name, profile=_SINGLE, *, local_repair=False, guided_fixture_plan=False):
    source, staging, state = _layout(root)
    operation_permissions = PermissionManager(mode="assist")
    router = _router(provider, model_name, operation_permissions)
    manager = _state_manager(state)
    agent = LocalModelAgent(
        router, operation_permissions, source, staging,
        allowed_writes={path: after for path, _, after in profile.changes} if guided_fixture_plan else None,
    )
    agents = AgentAdapterRegistry()
    agents.register(agent.agent_id, lambda: agent)
    orchestrator = AgentTaskOrchestrator(manager, agents, operation_permissions, max_workers=1)
    planner = PlanningService(
        router, local_repair=local_repair,
        single_coding_task=True,
        staged_text_changes=profile.changes if guided_fixture_plan else (),
    )
    coordinator = PlanCoordinator(orchestrator, planner)

    def read_patch(task_id, agent_id, dispatch_id):
        current = manager.load_managed_task(task_id)
        runs = current.agent_runs if current is not None else []
        # Local artifacts are task-scoped. This pilot never resumes an agent
        # or reuses a task's staging area for a second attempt.
        if len(runs) != 1 or agent_id != agent.agent_id or (
            runs[0].get("agent_id"), runs[0].get("dispatch_id")
        ) != (agent_id, dispatch_id):
            raise StagedVerificationError("No dispatch-bound staged patch is available.")
        return agent.read_artifact_bytes(task_id)

    verifier = StagedPatchVerifier(manager, read_patch, {profile.check_id: profile.compile_check()})
    return DevelopmentWorkflow(coordinator, verifier, read_patch, profile.check_id), orchestrator


def _create_run(path, profile):
    root = (path.expanduser().absolute() if path is not None
            else Path(tempfile.mkdtemp(prefix="aaran-development-")).resolve())
    if path is not None:
        root.mkdir()  # Refuse all existing directories, including existing projects.
    source, _, _ = _layout(root)
    source.mkdir()
    for name, before, _ in profile.changes:
        (source / name).write_bytes(before.encode("ascii"))
    (root / "pilot.txt").write_text(profile.marker, encoding="utf-8")
    return root


def _approval(workflow, plan_id):
    plan = workflow.coordinator.inspect_plan(plan_id)["plan"]
    print(json.dumps(plan, indent=2))  # Escapes control characters in model text.
    return serialized_input("Approve this plan for staging only? (y/n): ").strip().lower() == "y"


def _present(workflow, plan_id, profile, *, json_only=False):
    result = workflow.inspect(plan_id)
    data = None
    if result["ready_for_human_approval"]:
        # The only permitted output for this pilot is the fixed ASCII patch.
        data = workflow.preview(plan_id)
        if data != profile.expected_patch:
            raise TaskOrchestrationError("Unexpected patch when presenting the verified proposal.")
    print(json.dumps(result, indent=2))
    if data is not None and not json_only:
        print("Verified proposal for human approval (not applied):")
        print(data.decode("ascii"), end="")
    return result


def _prepare(workflow, objective, context, *, corrects=None):
    try:
        return workflow.prepare(objective, context, corrects=corrects)
    except ModelSelectionError:
        raise _PilotStageError("planning: model_unavailable") from None
    except _LocalOllamaPreflightError:
        raise
    except ModelError:
        raise _PilotStageError("planning: provider_request_failed") from None
    except (TaskStoreError, PermissionError):
        raise _PilotStageError("planning: save_failed") from None


class _PilotStageError(RuntimeError):
    """Fixed operator-facing stage/category, never external error text."""


async def _run(workflow, objective, profile):
    context = {"scope": "synthetic text fixture only", "policy": profile.policy,
               "required_plan": "Exactly one task with the coding capability. No execution or apply."}
    plan_id = _prepare(workflow, objective, context)
    print(f"Plan ID: {plan_id}", flush=True)
    result = await workflow.stage(plan_id, approved=_approval(workflow, plan_id))
    _present(workflow, plan_id, profile)
    if result["verification"] == "failed":
        correction = _prepare(workflow, objective, context, corrects=plan_id)
        print(f"Correction plan ID: {correction}", flush=True)
        await workflow.stage(correction, approved=_approval(workflow, correction))
        result = _present(workflow, correction, profile)
    return 0 if result["ready_for_human_approval"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="plan, stage, verify, and review a synthetic change")
    run.add_argument("objective")
    run.add_argument("--fixture-profile", choices=sorted(_PROFILES), default="message")
    run.add_argument("--guided-fixture-plan", action="store_true",
                     help="require an exact structured staging plan for the acceptance fixture")
    run.add_argument("--run-dir", type=Path, help="a directory that does not yet exist")
    run.add_argument("--ollama-model", metavar="INSTALLED_TAG",
                     help="opt in to a model already installed in the local Ollama service")
    preflight = sub.add_parser("preflight", help="check Ollama locally without running inference")
    preflight.add_argument("--ollama-model", required=True, metavar="INSTALLED_TAG")
    inspect = sub.add_parser("inspect", help="reopen a plan without inference or dispatch")
    inspect.add_argument("run_dir", type=Path)
    inspect.add_argument("plan_id")
    inspect.add_argument("--json", action="store_true", help="emit only JSON after rechecking the saved proposal")
    history = sub.add_parser("history", help="list saved plan IDs and correction links")
    history.add_argument("run_dir", type=Path)
    recover = sub.add_parser("recover", help="mark interrupted tasks paused; never rerun them")
    recover.add_argument("run_dir", type=Path)
    args = parser.parse_args(argv)
    if (args.command == "run" and args.guided_fixture_plan
            and (args.ollama_model is None or args.fixture_profile != "paired")):
        run.error("--guided-fixture-plan requires the paired fixture and a local Ollama model")
    orchestrator = None
    try:
        if args.command == "preflight":
            _check_local_ollama(args.ollama_model)
            print("Ollama is reachable, cloud features are disabled, and the tag is installed. No inference ran.")
            return 0
        model = "offline-fixture"
        if args.command == "run":
            profile = _PROFILES[args.fixture_profile]
            provider = _ScriptedProvider(profile)
            if args.ollama_model is not None:
                # Provider-specific composition only; the workflow is unchanged.
                provider = _ollama_provider(args.ollama_model)
                model = args.ollama_model
            root = _create_run(args.run_dir, profile)
            print(f"Run directory: {root}", flush=True)
        else:
            root = args.run_dir.expanduser().resolve()
            marker = root / "pilot.txt"
            if not marker.is_file() or marker.is_symlink() or marker.stat().st_size > 128:
                raise ValueError("Not an AARAN development pilot directory.")
            saved = marker.read_text(encoding="utf-8")
            profile = next((item for item in _PROFILES.values() if saved == item.marker), None)
            if profile is None:
                raise ValueError("Unknown AARAN development fixture profile.")
            if any(path.is_symlink() or path.resolve() != path for path in _layout(root)):
                raise ValueError("Redirected pilot directories are not supported.")
        if args.command == "history":
            print(json.dumps(_history(root), indent=2))
            return 0
        if args.command != "run":
            provider = _ScriptedProvider(profile)
        workflow, orchestrator = _compose(
            root, provider, model, profile,
            local_repair=args.command == "run" and args.ollama_model is not None,
            guided_fixture_plan=args.command == "run" and args.guided_fixture_plan,
        )
        if args.command == "inspect":
            _present(workflow, args.plan_id, profile, json_only=args.json)
            return 0
        if args.command == "recover":
            answer = serialized_input("Is the original run stopped? Mark interrupted tasks paused? (y/n): ")
            if answer.strip().lower() != "y":
                return 1
            records = orchestrator.recover_after_restart()
            print(json.dumps({task.task_id: task.status.value for task in records}, indent=2))
            return 0
        return asyncio.run(_run(workflow, args.objective, profile))
    except StructuredResponseError as error:
        print(f"Development pilot stopped [{error.stage}: {error.category}; responses={error.attempts}]. "
              "No changes were applied.", file=sys.stderr)
        if error.reasons:
            print("Response rejection codes: " + ", ".join(error.reasons), file=sys.stderr)
        return 2
    except _PilotStageError as error:
        print(f"Development pilot stopped [{error}]. No changes were applied.", file=sys.stderr)
        return 2
    except _LocalOllamaPreflightError as error:
        print(f"Local Ollama pilot stopped: {error}", file=sys.stderr)
        return 2
    except (EOFError, KeyboardInterrupt):
        print("Stopped. No changes were applied; use inspect to reopen saved history.", file=sys.stderr)
        return 2
    except (OSError, ValueError, ImportError, ModelError, TaskStoreError, RuntimeError) as error:
        # Do not echo provider/model output or paths from error text.
        print(f"Development pilot stopped ({type(error).__name__}). No changes were applied.", file=sys.stderr)
        return 2
    finally:
        if orchestrator is not None:
            orchestrator.close()


if __name__ == "__main__":
    raise SystemExit(main())
