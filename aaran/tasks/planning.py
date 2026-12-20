"""Provider-neutral planning, plan persistence, approval, and review services."""

import json
from math import isfinite
from copy import deepcopy
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from aaran.domain.models import Approval, Task, TaskResult, TaskStatus, TaskStep, utc_now
from aaran.models.contracts import ModelRequest

from .orchestrator import TaskOrchestrationError


class PlanValidationError(ValueError):
    """A proposed implementation plan is incomplete or inconsistent."""


@dataclass(frozen=True)
class PlannedTask:
    task_id: str
    description: str
    dependencies: tuple[str, ...] = ()
    required_agent_capabilities: tuple[str, ...] = ()
    expected_deliverables: tuple[str, ...] = ()
    completion_criteria: tuple[str, ...] = ()
    sensitive_operations: tuple[str, ...] = ()
    approval_requirements: tuple[str, ...] = ()

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class ImplementationPlan:
    objective: str
    tasks: tuple[PlannedTask, ...]
    relevant_context: dict[str, Any] = field(default_factory=dict)
    risks: tuple[str, ...] = ()
    uncertainties: tuple[str, ...] = ()
    plan_id: str | None = None

    def __post_init__(self):
        if not isinstance(self.objective, str) or not self.objective.strip():
            raise PlanValidationError("Plan objective must be a non-empty string.")
        if not 1 <= len(self.tasks) <= 30:
            raise PlanValidationError("A plan must contain between 1 and 30 tasks.")
        if not isinstance(self.relevant_context, dict):
            raise PlanValidationError("Relevant context must be a JSON object.")
        if any(not isinstance(task, PlannedTask) for task in self.tasks):
            raise PlanValidationError("Plan tasks must use the PlannedTask contract.")
        if not isinstance(self.risks, tuple) or not isinstance(self.uncertainties, tuple):
            raise PlanValidationError("Plan risks and uncertainties must be tuples of strings.")
        if any(not isinstance(item, str) or not item.strip() for item in self.risks + self.uncertainties):
            raise PlanValidationError("Plan risks and uncertainties must be non-empty strings.")
        identifiers = [task.task_id for task in self.tasks]
        if len({item.casefold() for item in identifiers}) != len(identifiers):
            raise PlanValidationError("Planned task ids must be unique.")
        known = set(identifiers)
        for task in self.tasks:
            if (
                not isinstance(task.task_id, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,50}", task.task_id)
                or not isinstance(task.description, str)
                or not task.description.strip()
            ):
                raise PlanValidationError("Each planned task needs a safe id and non-empty description.")
            for field_name in (
                "dependencies", "required_agent_capabilities", "expected_deliverables",
                "completion_criteria", "sensitive_operations", "approval_requirements",
            ):
                values = getattr(task, field_name)
                if not isinstance(values, tuple) or any(not isinstance(value, str) or not value.strip() for value in values):
                    raise PlanValidationError(f"Task {task.task_id!r} has invalid {field_name}.")
            if task.task_id in task.dependencies or not set(task.dependencies).issubset(known):
                raise PlanValidationError(f"Task {task.task_id!r} has an invalid dependency.")
        self._topological_order()
        try:
            encoded = json.dumps(self.to_dict(include_id=True), ensure_ascii=False)
        except (TypeError, ValueError) as error:
            raise PlanValidationError("Plan data must be JSON serializable.") from error
        if len(encoded.encode("utf-8")) > 240_000:
            raise PlanValidationError("Plan exceeds the supported size limit.")

    def _topological_order(self):
        by_id = {task.task_id: task for task in self.tasks}
        remaining = set(by_id)
        ordered = []
        while remaining:
            ready = sorted(item for item in remaining if set(by_id[item].dependencies).issubset(ordered))
            if not ready:
                raise PlanValidationError("Task dependencies contain a cycle.")
            ordered.extend(ready)
            remaining.difference_update(ready)
        return tuple(ordered)

    def ordered_tasks(self):
        by_id = {task.task_id: task for task in self.tasks}
        return tuple(by_id[item] for item in self._topological_order())

    def to_dict(self, include_id=True):
        result = {
            "objective": self.objective,
            "tasks": [task.to_dict() for task in self.tasks],
            "relevant_context": self.relevant_context,
            "risks": list(self.risks),
            "uncertainties": list(self.uncertainties),
        }
        if include_id and self.plan_id:
            result["plan_id"] = self.plan_id
        return result

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict):
            raise PlanValidationError("Plan must be a JSON object.")
        raw_tasks = value.get("tasks")
        if not isinstance(raw_tasks, list):
            raise PlanValidationError("Plan tasks must be a list.")
        tasks = []
        for item in raw_tasks:
            if not isinstance(item, dict):
                raise PlanValidationError("Each planned task must be an object.")
            tasks.append(PlannedTask(
                task_id=str(item.get("task_id", "")).strip(),
                description=str(item.get("description", "")).strip(),
                dependencies=_string_tuple(item.get("dependencies", ()), "dependencies"),
                required_agent_capabilities=_string_tuple(item.get("required_agent_capabilities", ()), "required_agent_capabilities"),
                expected_deliverables=_string_tuple(item.get("expected_deliverables", ()), "expected_deliverables"),
                completion_criteria=_string_tuple(item.get("completion_criteria", ()), "completion_criteria"),
                sensitive_operations=_string_tuple(item.get("sensitive_operations", ()), "sensitive_operations"),
                approval_requirements=_string_tuple(item.get("approval_requirements", ()), "approval_requirements"),
            ))
        context = value.get("relevant_context", {})
        if not isinstance(context, dict):
            raise PlanValidationError("relevant_context must be a JSON object.")
        return cls(
            objective=str(value.get("objective", "")).strip(),
            tasks=tuple(tasks),
            relevant_context=context,
            risks=_string_tuple(value.get("risks", ()), "risks"),
            uncertainties=_string_tuple(value.get("uncertainties", ()), "uncertainties"),
            plan_id=value.get("plan_id"),
        )


def _string_tuple(value, label):
    if not isinstance(value, (list, tuple)) or any(not isinstance(item, str) for item in value):
        raise PlanValidationError(f"{label} must be a list of strings.")
    return tuple(item.strip() for item in value if item.strip())


class _ContractMismatch(PlanValidationError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


class StructuredResponseError(PlanValidationError):
    """Safe category for a rejected final structured response."""

    def __init__(self, stage, category, attempts, reasons=()):
        self.stage = stage
        self.category = category
        self.attempts = attempts
        self.reasons = tuple(reasons)
        super().__init__(f"{stage}: {category} after {attempts} response(s)")


_TEXT = {"type": "string", "minLength": 1}
_LIST = {"type": "array", "items": _TEXT}
_TASK_LIST_FIELDS = (
    "dependencies", "required_agent_capabilities", "expected_deliverables",
    "completion_criteria", "sensitive_operations", "approval_requirements",
)
_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "objective": _TEXT,
        "tasks": {
            "type": "array", "minItems": 1, "maxItems": 30,
            "items": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,50}$"},
                    "description": _TEXT,
                    **{name: _LIST for name in _TASK_LIST_FIELDS},
                },
                "required": ["task_id", "description", "required_agent_capabilities"],
                "additionalProperties": False,
            },
        },
        "risks": _LIST, "uncertainties": _LIST,
    },
    "required": ["objective", "tasks"],
    "additionalProperties": False,
}
_REVIEW_LIST_FIELDS = (
    "findings", "missing_deliverables", "potential_problems", "recommended_corrections", "uncertainties",
)
_REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "overall_status": {"type": "string", "enum": ["complete", "incomplete", "uncertain"]},
        **{name: _LIST for name in _REVIEW_LIST_FIELDS},
        "recommended_handoff": {"anyOf": [
            {"type": "null"},
            {"type": "object", "properties": {
                "task_id": _TEXT, "agent_capabilities": _LIST, "reason": _TEXT,
            }, "required": ["task_id", "agent_capabilities", "reason"], "additionalProperties": False},
        ]},
    },
    "required": ["overall_status"],
    "additionalProperties": False,
}


def _decode_final_json(text):
    if not isinstance(text, str) or len(text) > 240_000:
        raise ValueError("missing_or_oversized_final_content")
    def unique_fields(pairs):
        fields = {}
        for key, value in pairs:
            if key in fields:
                raise ValueError("duplicate JSON field")
            fields[key] = value
        return fields

    def reject_constant(_):
        raise ValueError("non-finite JSON number")

    def finite_float(value):
        number = float(value)
        if not isfinite(number):
            raise ValueError("non-finite JSON number")
        return number

    return json.loads(text, object_pairs_hook=unique_fields,
                      parse_constant=reject_constant, parse_float=finite_float)


class PlanningService:
    """Ask the configured model router for a structured plan; never execute tools."""

    PLAN_SYSTEM_PROMPT = """Create a conservative implementation plan for the supplied objective and context.
Return JSON only with this shape:
{"objective":"...","tasks":[{"task_id":"short-unique-id","description":"...","dependencies":[],"required_agent_capabilities":[],"expected_deliverables":[],"completion_criteria":[],"sensitive_operations":[],"approval_requirements":[]}],"risks":[],"uncertainties":[]}
Use 1 to 30 concrete tasks. Dependencies refer to task_id values in this plan. Identify sensitive operations and required approvals explicitly. Never claim an approval was granted. Do not invoke tools or perform work."""

    REVIEW_SYSTEM_PROMPT = """Review the supplied plan and recorded agent results against each task's completion criteria and expected deliverables.
Return JSON only: {"overall_status":"complete|incomplete|uncertain","findings":[],"missing_deliverables":[],"potential_problems":[],"recommended_corrections":[],"recommended_handoff":null,"uncertainties":[]}.
recommended_handoff is null or an object with task_id, agent_capabilities, and reason. Do not execute tools, change results, grant approval, or claim evidence that is not present."""

    def __init__(self, model_router, context_provider=None, *, local_repair=False, single_coding_task=False,
                 staged_text_changes=()):
        if model_router is None:
            raise ValueError("Planning requires the configured ModelRouter.")
        self.model_router = model_router
        self.context_provider = context_provider
        self.local_repair = local_repair
        self.single_coding_task = single_coding_task
        self.staged_text_changes = tuple(staged_text_changes)

    def _request_structured(self, stage, system, payload, schema, validate, max_tokens):
        # Never resend invalid output or reasoning, only trusted retry instructions.
        attempts = 2 if self.local_repair else 1
        repair_text = (
            " The previous response was unusable. Return exactly one JSON object matching the schema. "
            "Do not include markdown, reasoning, commentary, or tool calls."
        )
        reasons = []
        for attempt in range(1, attempts + 1):
            response = self.model_router.complete(ModelRequest(
                messages=[
                    {"role": "system", "content": system + (repair_text if attempt > 1 else "")},
                    {"role": "user", "content": payload},
                ],
                task_type=stage, required_capabilities=frozenset({"chat", "json_output"}),
                sensitive=True, json_mode=True, max_output_tokens=max_tokens,
                required_data_boundary="local" if self.local_repair else None,
                response_schema=deepcopy(schema),
            ))
            category = "unexpected_tool_calls"
            if not response.tool_calls:
                try:
                    result = _decode_final_json(response.text)
                except (ValueError, RecursionError):
                    category = "missing_final_json" if not response.text else "invalid_json"
                else:
                    try:
                        return validate(result)
                    except _ContractMismatch as error:
                        category = "invalid_contract"
                        reasons.append(error.reason)
                        continue
                    except (PlanValidationError, UnicodeError, RecursionError):
                        category = "invalid_contract"
            reasons.append(category)
        raise StructuredResponseError(stage, category, attempts, reasons)

    def _validate_plan_response(self, decoded):
        if not isinstance(decoded, dict) or not isinstance(decoded.get("objective"), str):
            raise _ContractMismatch("objective_missing_or_invalid")
        raw_tasks = decoded.get("tasks")
        if (not isinstance(raw_tasks, list) or not 1 <= len(raw_tasks) <= 30 or any(
            not isinstance(item, dict) or not isinstance(item.get("task_id"), str)
            or not isinstance(item.get("description"), str) for item in raw_tasks
        )):
            raise _ContractMismatch("task_list_or_fields_invalid")
        decoded = dict(decoded)
        decoded.pop("plan_id", None)
        plan = ImplementationPlan.from_dict(decoded)
        if self.single_coding_task and len(plan.tasks) != 1:
            raise _ContractMismatch("expected_one_task")
        if self.single_coding_task and "coding" not in plan.tasks[0].required_agent_capabilities:
            raise _ContractMismatch("coding_capability_missing")
        return plan

    def _plan_staged_text(self, objective, context):
        expected = [{"path": path, "before": before, "after": after}
                    for path, before, after in self.staged_text_changes]
        fields = {"task_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,50}$"}}
        fields["edits"] = {"type": "array", "minItems": len(expected), "maxItems": len(expected),
                           "items": {"anyOf": [
                               {"type": "object", "properties": {
                                   key: {"type": "string", "enum": [value]} for key, value in entry.items()
                               }, "required": list(entry), "additionalProperties": False}
                               for entry in expected
                           ]}}
        schema = {"type": "object", "properties": fields, "required": list(fields),
                  "additionalProperties": False}

        def validate(raw):
            if not isinstance(raw, dict) or set(raw) != {"task_id", "edits"}:
                raise _ContractMismatch("staged_edit_plan_fields_invalid")
            task_id = raw["task_id"]
            if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,50}", task_id):
                raise _ContractMismatch("task_id_invalid")
            if (not isinstance(raw["edits"], list) or len(raw["edits"]) != len(expected)
                    or any(raw["edits"].count(edit) != 1 for edit in expected)):
                raise _ContractMismatch("staged_edits_do_not_match_fixture")
            task = PlannedTask(
                task_id, context["policy"] + " Use only staging file tools. Do not create or execute a script.",
                required_agent_capabilities=("coding",),
                expected_deliverables=tuple(edit["path"] for edit in expected),
                completion_criteria=("Use the exact approved file contents, including final newlines.",),
            )
            return ImplementationPlan(objective, (task,), relevant_context=context)

        system = ("Plan one staging-only task by returning a task_id and an edits array. "
                  "Copy each authorised path and its exact before and after text, including the final newline, "
                  "once in the array. Return JSON only with those fields. "
                  "No script, shell, commands, execution, or application of changes is allowed.")
        payload = json.dumps({"objective": objective, "authorised_edits": expected}, ensure_ascii=False)
        return self._request_structured("planning", system, payload, schema, validate, 1500)

    def create_plan(self, objective, relevant_context=None):
        if not isinstance(objective, str) or not objective.strip():
            raise PlanValidationError("Objective must be a non-empty string.")
        if relevant_context is None and self.context_provider is not None:
            relevant_context = self.context_provider(objective)
        relevant_context = dict(relevant_context or {})
        if self.staged_text_changes:
            return self._plan_staged_text(objective, relevant_context)
        user_payload = json.dumps(
            {"objective": objective, "relevant_context": relevant_context},
            ensure_ascii=False,
        )
        schema = deepcopy(_PLAN_SCHEMA)
        if self.single_coding_task:
            schema["properties"]["tasks"]["maxItems"] = 1
            schema["properties"]["tasks"]["items"]["properties"]["required_agent_capabilities"] = {
                "type": "array", "items": _TEXT, "minItems": 1,
            }
        system = self.PLAN_SYSTEM_PROMPT
        if self.single_coding_task:
            system += " For this pilot return exactly one task and include coding in its required_agent_capabilities."
        plan = self._request_structured(
            "planning", system, user_payload, schema, self._validate_plan_response, 4000,
        )
        if plan.objective.strip() != objective.strip():
            plan = ImplementationPlan(
                objective=objective.strip(), tasks=plan.tasks,
                relevant_context=plan.relevant_context or relevant_context,
                risks=plan.risks, uncertainties=plan.uncertainties,
            )
        elif not plan.relevant_context and relevant_context:
            plan = ImplementationPlan(
                objective=plan.objective, tasks=plan.tasks,
                relevant_context=relevant_context, risks=plan.risks,
                uncertainties=plan.uncertainties,
            )
        return plan

    def review(self, plan, task_results):
        plan = plan if isinstance(plan, ImplementationPlan) else ImplementationPlan.from_dict(plan)
        payload = json.dumps({"plan": plan.to_dict(), "task_results": task_results}, ensure_ascii=False)
        return self._request_structured(
            "review", self.REVIEW_SYSTEM_PROMPT, payload, _REVIEW_SCHEMA, self._validate_review, 3000,
        )

    @staticmethod
    def _validate_review(result):
        if not isinstance(result, dict) or result.get("overall_status") not in ("complete", "incomplete", "uncertain"):
            raise PlanValidationError("Review JSON has an invalid overall_status.")
        for key in _REVIEW_LIST_FIELDS:
            result[key] = list(_string_tuple(result.get(key, []), key))
        handoff = result.get("recommended_handoff")
        if handoff is not None and not isinstance(handoff, dict):
            raise PlanValidationError("recommended_handoff must be an object or null.")
        return result


class PlanCoordinator:
    """Persist plans and dispatch their dependency-ready tasks after explicit approval."""

    def __init__(self, orchestrator, planning_service, max_review_iterations=3):
        if orchestrator is None or planning_service is None:
            raise ValueError("Plan coordination requires an orchestrator and planning service.")
        if max_review_iterations < 1:
            raise ValueError("max_review_iterations must be positive.")
        self.orchestrator = orchestrator
        self.task_manager = orchestrator.task_manager
        self.registry = orchestrator.agent_registry
        self.planning_service = planning_service
        self.max_review_iterations = int(max_review_iterations)

    def save_plan(self, plan):
        plan = plan if isinstance(plan, ImplementationPlan) else ImplementationPlan.from_dict(plan)
        record = Task(
            goal=plan.objective,
            steps=[TaskStep(index, item.description) for index, item in enumerate(plan.ordered_tasks(), 1)],
            status=TaskStatus.AWAITING_APPROVAL,
            context=dict(plan.relevant_context),
            metadata={
                "record_type": "implementation_plan",
                "implementation_plan": plan.to_dict(include_id=False),
                "plan_state": "awaiting_user_approval",
                "planned_task_ids": {},
                "review_history": [],
                "max_review_iterations": self.max_review_iterations,
            },
        )
        record.progress.append({"event": "plan_created", "at": utc_now(), "details": {"task_count": len(plan.tasks)}})
        self.task_manager.save_managed_task(record)
        return record

    def create_plan(self, objective, relevant_context=None):
        return self.save_plan(self.planning_service.create_plan(objective, relevant_context))

    def inspect_plan(self, plan_id):
        record = self._load(plan_id)
        return {
            "plan_id": record.task_id,
            "state": record.metadata.get("plan_state"),
            "plan": record.metadata.get("implementation_plan"),
            "task_ids": dict(record.metadata.get("planned_task_ids", {})),
            "agent_selection": dict(record.metadata.get("agent_selection", {})),
            "missing_agents": dict(record.metadata.get("missing_agents", {})),
            "review_history": list(record.metadata.get("review_history", [])),
            "approvals": [asdict(item) for item in record.approvals],
        }

    def approve_plan(self, plan_id, approved):
        if not isinstance(approved, bool):
            raise ValueError("Approval must be an explicit boolean user decision.")
        record = self._load(plan_id)
        if record.metadata.get("record_type") != "implementation_plan":
            raise PlanValidationError("Task is not a persisted implementation plan.")
        if record.metadata.get("plan_state") != "awaiting_user_approval":
            raise TaskOrchestrationError("Plan is no longer awaiting approval.")
        scope = f"plan:{record.task_id}"
        record.approvals.append(Approval("implementation_plan_dispatch", scope, approved))
        record.metadata["plan_state"] = "approved" if approved else "declined"
        record.status = TaskStatus.PENDING if approved else TaskStatus.CANCELLED
        record.progress.append({"event": "plan_approval", "at": utc_now(), "details": {"approved": approved}})
        self.task_manager.save_managed_task(record)
        return record

    async def dispatch_plan(self, plan_id, timeout_seconds=None):
        record = self._load(plan_id)
        if record.metadata.get("plan_state") not in {
            "approved", "dispatching", "dispatch_incomplete", "blocked_missing_agent",
        }:
            raise TaskOrchestrationError("The plan requires explicit user approval before dispatch.")
        plan = ImplementationPlan.from_dict(record.metadata["implementation_plan"])
        plan_task_ids = dict(record.metadata.get("planned_task_ids", {}))
        planned = {item.task_id: item for item in plan.tasks}
        agent_ids = {}
        selection_reasons = {}
        missing = {}
        for item in plan.ordered_tasks():
            try:
                agent_ids[item.task_id], selection_reasons[item.task_id] = self._select_agent(item.required_agent_capabilities)
            except TaskOrchestrationError as error:
                missing[item.task_id] = str(error)
        if missing:
            record.metadata["plan_state"] = "blocked_missing_agent"
            record.metadata["missing_agents"] = missing
            record.progress.append({"event": "plan_blocked_missing_agent", "at": utc_now(), "details": missing})
            self.task_manager.save_managed_task(record)
            return {"plan_id": plan_id, "state": "blocked_missing_agent", "missing_agents": missing, "tasks": []}

        deterministic_ids = {
            item.task_id: "plan_" + re.sub(r"[^A-Za-z0-9_-]", "", plan_id)[:40] + "_" + re.sub(r"[^A-Za-z0-9_-]", "", item.task_id)
            for item in plan.tasks
        }
        record.metadata["planned_task_ids"] = deterministic_ids
        record.metadata["agent_selection"] = selection_reasons
        record.metadata["plan_state"] = "dispatching"
        self.task_manager.save_managed_task(record)
        approval = Approval("implementation_plan_dispatch", f"plan:{plan_id}", True)
        for item in plan.ordered_tasks():
            task_id = deterministic_ids[item.task_id]
            plan_task_ids[item.task_id] = task_id
            try:
                existing = self.orchestrator.get_task(task_id)
                if existing.metadata.get("plan_id") != plan_id or existing.metadata.get("planned_task_id") != item.task_id:
                    raise TaskOrchestrationError("A deterministic plan task id conflicts with an existing task.")
            except KeyError:
                existing = self.orchestrator.create_task(
                    item.description, agent_ids[item.task_id],
                    context={
                        "implementation_plan_id": plan_id,
                        "planned_task_id": item.task_id,
                        "dependencies": [plan_task_ids[dep] for dep in item.dependencies],
                        "expected_deliverables": list(item.expected_deliverables),
                        "completion_criteria": list(item.completion_criteria),
                        "sensitive_operations": list(item.sensitive_operations),
                        "approval_requirements": list(item.approval_requirements),
                        "required_agent_capabilities": list(item.required_agent_capabilities),
                        "relevant_context": plan.relevant_context,
                    },
                    metadata={
                        "plan_id": plan_id,
                        "planned_task_id": item.task_id,
                        "implementation_plan_id": plan_id,
                        "required_agent_capabilities": list(item.required_agent_capabilities),
                        "sensitive_operations": list(item.sensitive_operations),
                        "approval_requirements": list(item.approval_requirements),
                        "plan_dependencies": [deterministic_ids[dep] for dep in item.dependencies],
                    },
                    task_id=task_id,
                )
                existing.approvals.append(approval)
                self.task_manager.save_managed_task(existing)
            else:
                if not any(a.action == approval.action and a.scope == approval.scope and a.approved for a in existing.approvals):
                    existing.approvals.append(approval)
                    self.task_manager.save_managed_task(existing)

        outcomes = {}
        for item in plan.ordered_tasks():
            dependency_ids = [deterministic_ids[dep] for dep in item.dependencies]
            dependencies = [self.orchestrator.get_task(dep_id) for dep_id in dependency_ids]
            if any(task.status != TaskStatus.COMPLETED for task in dependencies):
                outcomes[item.task_id] = {"task_id": deterministic_ids[item.task_id], "state": "blocked_dependency"}
                continue
            current = self.orchestrator.get_task(deterministic_ids[item.task_id])
            if current.status == TaskStatus.COMPLETED:
                outcomes[item.task_id] = {"task_id": current.task_id, "state": "completed"}
                continue
            if current.status == TaskStatus.RUNNING:
                outcomes[item.task_id] = {"task_id": current.task_id, "state": "running"}
                continue
            if current.status in {TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.TIMED_OUT}:
                outcomes[item.task_id] = {"task_id": current.task_id, "state": current.status.value}
                continue
            try:
                task = await self.orchestrator.dispatch(
                    deterministic_ids[item.task_id], timeout_seconds=timeout_seconds
                )
                outcomes[item.task_id] = {"task_id": task.task_id, "state": task.status.value}
            except Exception as error:
                outcomes[item.task_id] = {
                    "task_id": deterministic_ids[item.task_id],
                    "state": "dispatch_failed",
                    "error": type(error).__name__,
                }
                continue
        record = self._load(plan_id)
        record.metadata["plan_state"] = "completed" if outcomes and all(
            item.get("state") == "completed" for item in outcomes.values()
        ) else "dispatch_incomplete"
        record.metadata["planned_task_ids"] = deterministic_ids
        record.metadata["dispatch_outcomes"] = outcomes
        record.progress.append({"event": "plan_dispatch_finished", "at": utc_now(), "details": outcomes})
        self.task_manager.save_managed_task(record)
        return {
            "plan_id": plan_id,
            "state": record.metadata["plan_state"],
            "selected_agents": selection_reasons,
            "tasks": outcomes,
        }

    def review_plan(self, plan_id):
        record = self._load(plan_id)
        if record.metadata.get("record_type") != "implementation_plan":
            raise PlanValidationError("Task is not a persisted implementation plan.")
        history = list(record.metadata.get("review_history", []))
        if len(history) >= self.max_review_iterations:
            raise TaskOrchestrationError("The bounded plan review limit has been reached.")
        plan = ImplementationPlan.from_dict(record.metadata["implementation_plan"])
        ids = record.metadata.get("planned_task_ids", {})
        results = []
        for item in plan.tasks:
            task_id = ids.get(item.task_id)
            if not task_id:
                results.append({"planned_task_id": item.task_id, "status": "not_dispatched", "result": None, "artifacts": []})
                continue
            task = self.orchestrator.get_task(task_id)
            results.append({
                "planned_task_id": item.task_id,
                "task_id": task_id,
                "description": item.description,
                "completion_criteria": list(item.completion_criteria),
                "expected_deliverables": list(item.expected_deliverables),
                "status": task.status.value,
                "result": task.result.to_dict() if task.result else None,
                "artifacts": task.artifacts,
                "agent_runs": task.agent_runs,
            })
        try:
            review = self.planning_service.review(plan, results)
        except Exception as error:
            history.append({
                "iteration": len(history) + 1,
                "created_at": utc_now(),
                "error": type(error).__name__,
            })
            record.metadata["review_history"] = history
            record.metadata["last_review_error"] = type(error).__name__
            record.progress.append({"event": "plan_review_failed", "at": utc_now(), "details": {"error": type(error).__name__}})
            self.task_manager.save_managed_task(record)
            raise
        history.append({"iteration": len(history) + 1, "created_at": utc_now(), "review": review})
        record.metadata["review_history"] = history
        record.metadata["last_review"] = review
        record.progress.append({"event": "plan_review_completed", "at": utc_now(), "details": {"iteration": len(history), "status": review["overall_status"]}})
        self.task_manager.save_managed_task(record)
        return review

    def _select_agent(self, required):
        required = frozenset(required)
        rejected = []
        for agent in self.registry.describe_agents():
            agent_id = agent["agent_id"]
            if not agent.get("enabled"):
                rejected.append(f"{agent_id}: disabled")
                continue
            if not agent.get("available"):
                rejected.append(f"{agent_id}: {agent.get('reason') or 'unavailable'}")
                continue
            operations = set(agent.get("operations", ()))
            capabilities = set(agent.get("task_capabilities", ()))
            if "submit" in operations and required.issubset(capabilities):
                names = ", ".join(sorted(required)) or "submit"
                return agent_id, f"Advertises required capabilities: {names}."
            rejected.append(f"{agent_id}: missing {', '.join(sorted(required - capabilities)) or 'submit operation'}")
        label = ", ".join(sorted(required)) or "submission"
        detail = "; ".join(rejected) or "no agents are registered"
        raise TaskOrchestrationError(
            f"No available agent advertises required capabilities ({label}). Agent checks: {detail}."
        )

    def _load(self, plan_id):
        record = self.task_manager.load_managed_task(plan_id)
        if record is None:
            raise KeyError(f"Persisted plan {plan_id!r} was not found.")
        return record
