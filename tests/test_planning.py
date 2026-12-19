import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from aaran.agents.contracts import (
    AgentAdapter, AgentCapabilities, AgentProgress, AgentResult,
)
from aaran.agents.registry import AgentAdapterRegistry
from aaran.domain.models import Approval, TaskStatus
from aaran.models.contracts import ModelProviderError, ModelResponse
from aaran.models import ModelRegistry, ModelRouter, ModelSelectionSettings, ModelSpec, ProviderSpec
from aaran.models.contracts import ProviderCapabilities
from aaran.tasks import (
    AgentTaskOrchestrator, ImplementationPlan, PlanCoordinator,
    PlanValidationError, PlanningService, TaskManager, TaskRepository,
)
from security import PermissionManager


class FakeRouter:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def complete(self, request):
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return ModelResponse(response, "fake", "fake-model")


class FakeAgent(AgentAdapter):
    agent_id = "builder"
    capabilities = AgentCapabilities(
        frozenset({"submit", "progress", "result", "artifacts"}),
        data_boundary="local",
        task_capabilities=frozenset({"implementation"}),
    )

    def __init__(self, fail=False):
        self.requests = []
        self.fail = fail

    def submit_task(self, request, on_progress=None):
        self.requests.append(request)
        if self.fail:
            raise RuntimeError("fake failure")
        if on_progress:
            on_progress(AgentProgress(request.task_id, "working", {"status": "done"}))
        return AgentResult(request.task_id, "completed", "fake result")

    def get_result(self, task_id):
        return AgentResult(task_id, "completed", "fake result")

    def get_artifacts(self, task_id):
        return ()


class TestingAgent(FakeAgent):
    agent_id = "qa"
    capabilities = AgentCapabilities(
        frozenset({"submit", "progress", "result", "artifacts"}),
        data_boundary="local", task_capabilities=frozenset({"testing"}),
    )


def plan_json():
    return json.dumps({
        "objective": "Implement a safe feature",
        "tasks": [
            {
                "task_id": "design", "description": "Define the feature",
                "dependencies": [], "required_agent_capabilities": ["implementation"],
                "expected_deliverables": ["design notes"],
                "completion_criteria": ["API is described"],
                "sensitive_operations": [], "approval_requirements": [],
            },
            {
                "task_id": "test", "description": "Test the feature",
                "dependencies": ["design"], "required_agent_capabilities": ["testing"],
                "expected_deliverables": ["test report"],
                "completion_criteria": ["tests pass"],
                "sensitive_operations": ["execute tests"],
                "approval_requirements": ["agent execution approval"],
            },
        ],
        "relevant_context": {}, "risks": ["test changes"], "uncertainties": [],
    })


class PlanningContractTests(unittest.TestCase):
    def test_plan_validation_rejects_bad_dependencies_and_cycles(self):
        base = json.loads(plan_json())
        base["tasks"][0]["dependencies"] = ["missing"]
        with self.assertRaises(PlanValidationError):
            ImplementationPlan.from_dict(base)
        base = json.loads(plan_json())
        base["tasks"][0]["dependencies"] = ["test"]
        with self.assertRaisesRegex(PlanValidationError, "cycle"):
            ImplementationPlan.from_dict(base)

    def test_planning_uses_provider_router_and_supplied_context_without_tools(self):
        router = FakeRouter([plan_json()])
        service = PlanningService(router)
        plan = service.create_plan("Implement a safe feature", {"known": "context"})
        self.assertEqual(plan.relevant_context, {"known": "context"})
        self.assertEqual(router.requests[0].task_type, "planning")
        self.assertTrue(router.requests[0].json_mode)
        self.assertEqual(router.requests[0].tools, [])
        self.assertTrue(router.requests[0].sensitive)

    def test_ambiguous_or_nonfinite_planning_json_requires_clean_local_retry(self):
        accepted = plan_json()
        bad_responses = (
            accepted.replace('"task_id": "design"', '"task_id": "ignored", "task_id": "design"'),
            accepted.replace('"relevant_context": {}', '"relevant_context": {"value": NaN}'),
            accepted.replace('"relevant_context": {}', '"relevant_context": {"value": 1e9999}'),
        )
        for bad in bad_responses:
            with self.subTest(response=bad):
                router = FakeRouter([bad, accepted])
                plan = PlanningService(router, local_repair=True).create_plan("Implement a safe feature")
                self.assertEqual(plan.relevant_context, {})
                self.assertEqual(len(router.requests), 2)
                self.assertTrue(all(req.required_data_boundary == "local" for req in router.requests))
                self.assertEqual(router.requests[1].messages[1], router.requests[0].messages[1])
                self.assertIn("previous response was unusable", router.requests[1].messages[0]["content"])
                self.assertNotIn(bad, router.requests[1].messages[0]["content"])

    def test_conflicting_review_status_is_not_accepted(self):
        router = FakeRouter(['{"overall_status":"incomplete","overall_status":"complete"}'])
        service = PlanningService(router)
        with self.assertRaisesRegex(PlanValidationError, "review: invalid_json"):
            service.review(ImplementationPlan.from_dict(json.loads(plan_json())), [])

    def test_provider_failure_is_reported_without_creating_a_plan(self):
        service = PlanningService(FakeRouter([ModelProviderError("fake", "offline")]))
        with self.assertRaises(ModelProviderError):
            service.create_plan("Do work")

    def test_planning_contract_works_with_distinct_registered_model_providers(self):
        class Provider:
            capabilities = ProviderCapabilities(frozenset({"chat", "json_output"}))

            def __init__(self, provider_id):
                self.provider_id = provider_id

            def is_available(self, _model):
                return True

            def generate(self, model, _request):
                return ModelResponse(plan_json(), self.provider_id, model.model_id)

        for provider_id in ("local_fake", "alternate_fake"):
            model_id = provider_id + "-model"
            registry = ModelRegistry(
                [ProviderSpec(provider_id, provider_id, True, True)],
                [ModelSpec(model_id, provider_id, "fake-v1", frozenset({"chat", "json_output"}), task_types=frozenset({"planning"}))],
                model_id,
            )
            router = ModelRouter(
                registry, {provider_id: Provider(provider_id)},
                PermissionManager(mode="assist"),
                ModelSelectionSettings(local_only=True),
            )
            plan = PlanningService(router).create_plan("Implement a safe feature")
            self.assertEqual(plan.objective, "Implement a safe feature")
            self.assertEqual(router.usage.records[0].provider_id, provider_id)


class PlanCoordinationTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.permissions = PermissionManager(mode="assist", approved_task=True)
        self.manager = TaskManager(
            TaskRepository(Path(self.tempdir.name)),
            permission_manager=self.permissions,
            authorization_root=Path(self.tempdir.name),
            legacy_projection=False,
        )
        self.registry = AgentAdapterRegistry()
        self.adapter = FakeAgent()
        self.registry.register("builder", lambda: self.adapter)
        self.qa = TestingAgent()
        self.registry.register("qa", lambda: self.qa)
        self.orchestrator = AgentTaskOrchestrator(self.manager, self.registry, self.permissions)
        self.addCleanup(self.orchestrator.close)
        self.router = FakeRouter([plan_json()])
        self.service = PlanningService(self.router)
        self.coordinator = PlanCoordinator(self.orchestrator, self.service, max_review_iterations=2)

    def test_plan_persists_and_requires_explicit_approval_before_dispatch(self):
        record = self.coordinator.create_plan("Implement a safe feature", {"branch": "main"})
        restarted = TaskRepository(Path(self.tempdir.name)).load(record.task_id)
        self.assertEqual(restarted.metadata["plan_state"], "awaiting_user_approval")
        self.assertEqual(restarted.metadata["implementation_plan"]["objective"], "Implement a safe feature")
        with self.assertRaisesRegex(Exception, "explicit user approval"):
            asyncio.run(self.coordinator.dispatch_plan(record.task_id))
        self.assertEqual(self.adapter.requests, [])

    def test_approval_dispatches_in_dependency_order_and_preserves_plan_ids(self):
        record = self.coordinator.create_plan("Implement a safe feature")
        self.coordinator.approve_plan(record.task_id, True)
        result = asyncio.run(self.coordinator.dispatch_plan(record.task_id))
        self.assertEqual(result["state"], "completed")
        tasks = self.adapter.requests + self.qa.requests
        self.assertEqual([r.goal for r in self.adapter.requests], ["Define the feature"])
        self.assertEqual([r.goal for r in self.qa.requests], ["Test the feature"])
        self.assertNotEqual(self.adapter.requests[0].task_id, record.task_id)
        self.assertEqual(self.qa.requests[0].context["dependencies"][0], self.adapter.requests[0].task_id)
        for request in tasks:
            saved = self.orchestrator.get_task(request.task_id)
            self.assertTrue(any(a.action == "implementation_plan_dispatch" and a.approved for a in saved.approvals))
        self.assertEqual(self.coordinator.inspect_plan(record.task_id)["state"], "completed")

    def test_direct_dispatch_of_plan_child_still_requires_plan_approval(self):
        record = self.coordinator.create_plan("Implement a safe feature")
        # A plan approval is not inferred from a generic PermissionManager grant.
        child = self.orchestrator.create_task(
            "Unapproved plan child", "builder",
            metadata={"implementation_plan_id": record.task_id},
        )
        result = asyncio.run(self.orchestrator.dispatch(child.task_id))
        self.assertEqual(result.status, TaskStatus.AWAITING_APPROVAL)
        self.assertFalse(self.adapter.requests)

    def test_direct_dispatch_cannot_bypass_unfinished_plan_dependencies(self):
        record = self.coordinator.create_plan("Implement a safe feature")
        self.coordinator.approve_plan(record.task_id, True)
        prerequisite = self.orchestrator.create_task("Prerequisite", "builder")
        child = self.orchestrator.create_task(
            "Dependent", "builder",
            metadata={
                "implementation_plan_id": record.task_id,
                "plan_dependencies": [prerequisite.task_id],
            },
        )
        child.approvals.append(Approval("implementation_plan_dispatch", f"plan:{record.task_id}", True))
        self.manager.save_managed_task(child)
        result = asyncio.run(self.orchestrator.dispatch(child.task_id))
        self.assertEqual(result.status, TaskStatus.PAUSED)
        self.assertEqual(result.metadata["orchestration_state"], "blocked_dependency")
        self.assertFalse(self.adapter.requests)

    def test_missing_agent_capability_is_reported_without_dispatch(self):
        record = self.coordinator.create_plan("Implement a safe feature")
        self.coordinator.approve_plan(record.task_id, True)
        self.adapter.capabilities = AgentCapabilities(
            frozenset({"submit", "progress", "result", "artifacts"}),
            data_boundary="local", task_capabilities=frozenset(),
        )
        self.qa.capabilities = AgentCapabilities(
            frozenset({"submit", "progress", "result", "artifacts"}),
            data_boundary="local", task_capabilities=frozenset(),
        )
        result = asyncio.run(self.coordinator.dispatch_plan(record.task_id))
        self.assertEqual(result["state"], "blocked_missing_agent")
        self.assertIn("implementation", result["missing_agents"]["design"])
        self.assertFalse(self.adapter.requests)

    def test_review_is_persisted_bounded_and_can_recommend_correction(self):
        record = self.coordinator.create_plan("Implement a safe feature")
        review_json = json.dumps({
            "overall_status": "incomplete", "findings": ["criterion missing"],
            "missing_deliverables": ["test report"], "potential_problems": [],
            "recommended_corrections": ["Add a regression test"],
            "recommended_handoff": {"task_id": "test", "agent_capabilities": ["testing"], "reason": "verify"},
            "uncertainties": [],
        })
        review_service = PlanningService(FakeRouter([review_json, review_json]))
        coordinator = PlanCoordinator(self.orchestrator, review_service, max_review_iterations=1)
        review = coordinator.review_plan(record.task_id)
        self.assertEqual(review["recommended_corrections"], ["Add a regression test"])
        saved = self.manager.load_managed_task(record.task_id)
        self.assertEqual(len(saved.metadata["review_history"]), 1)
        with self.assertRaisesRegex(Exception, "review limit"):
            coordinator.review_plan(record.task_id)

    def test_failed_agent_is_recorded_and_does_not_dispatch_dependent_task(self):
        self.adapter.fail = True
        record = self.coordinator.create_plan("Implement a safe feature")
        self.coordinator.approve_plan(record.task_id, True)
        result = asyncio.run(self.coordinator.dispatch_plan(record.task_id))
        self.assertIn(result["state"], {"dispatch_incomplete", "dispatching"})
        self.assertEqual(result["tasks"]["design"]["state"], "failed")
        self.assertEqual(result["tasks"]["test"]["state"], "blocked_dependency")
        saved = self.orchestrator.get_task(result["tasks"]["design"]["task_id"])
        self.assertEqual(saved.status, TaskStatus.FAILED)
        self.assertTrue(saved.agent_runs)


if __name__ == "__main__":
    unittest.main()
