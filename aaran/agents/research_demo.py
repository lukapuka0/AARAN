"""Explicit offline demo for the fixture-backed public research seam.

Run with: python -B -m aaran.agents.research_demo
This module is deliberately absent from the default agent registry.
"""

import argparse
import json
import tempfile
from pathlib import Path
from uuid import uuid4

from .contracts import AgentAdapter, AgentCapabilities, AgentResult, AgentTaskRequest
from .registry import AgentAdapterRegistry
from .research import (
    PermissionCheckedResearchTools,
    PublicResearchWorkflow,
    PublicSource,
    ResearchPermissionDenied,
)
from aaran.domain.models import Approval, TaskResult, TaskStatus
from aaran.tasks import AgentTaskOrchestrator, TaskManager, TaskRepository
from security import PermissionManager


class _DemoBackend:
    def __init__(self):
        self.calls = []
        self.source = PublicSource(
            "demo-source-1",
            "https://example.test/fixtures/research/1",
            "AARAN offline fixture source",
            "Fixture evidence says the sample system has three documented components.",
        )

    def search(self, query, *, limit):
        self.calls.append("search")
        return [self.source][:limit]

    def fetch(self, url):
        self.calls.append("fetch")
        if url != self.source.url:
            raise ValueError("Unknown fixture URL.")
        return self.source


class _DemoComposer:
    def compose(self, objective, sources):
        count = sum("three documented components" in source.text for source in sources)
        return f"Fixture evidence supports {count} source statement(s). [demo-source-1]"


class _FixtureResearchAgent(AgentAdapter):
    agent_id = "offline_research_demo"
    capabilities = AgentCapabilities(
        frozenset({"submit", "progress", "result", "artifacts"}),
        data_boundary="local",
        task_capabilities=frozenset({"research"}),
    )

    def __init__(self, workflow):
        self.workflow = workflow
        self.results = {}

    def submit_task(self, request, on_progress=None):
        report = self.workflow.run(request.goal)
        result = AgentResult(
            request.task_id,
            "completed",
            report.summary,
            evidence=tuple({
                "source_id": item.source_id,
                "url": item.url,
                "title": item.title,
            } for item in report.citations),
            metadata={"access_log": report.access_log, "fixture_only": True},
        )
        self.results[request.task_id] = result
        return result

    def get_result(self, task_id):
        return self.results[task_id]

    def get_artifacts(self, task_id):
        self.get_result(task_id)
        return ()


def run_demo(*, persist_fixture=False):
    backend = _DemoBackend()
    permissions = PermissionManager(mode="autonomous")
    tools = PermissionCheckedResearchTools(backend, permissions)
    registry = AgentAdapterRegistry()
    registry.register(
        "offline_research_demo",
        lambda: _FixtureResearchAgent(PublicResearchWorkflow(tools, _DemoComposer())),
    )
    adapter = registry.create("offline_research_demo")
    task_id = "offline-research-" + uuid4().hex[:12]
    manager = None
    orchestrator = None
    persistence_root = None
    if persist_fixture:
        persistence_root = Path(tempfile.mkdtemp(prefix="aaran-research-fixture-")).resolve()
        manager = TaskManager(
            TaskRepository(persistence_root),
            permission_manager=permissions,
            authorization_root=persistence_root,
            legacy_projection=False,
        )
        orchestrator = AgentTaskOrchestrator(manager, registry, permissions)
        orchestrator.create_task(
            "Summarize the public fixture and cite it.",
            "offline_research_demo",
            task_id=task_id,
            metadata={"fixture_only": True},
        )
        approved = permissions.authorize(
            "agent_task", target=f"Run fixture-only research task {task_id}"
        )
        task = orchestrator.get_task(task_id)
        task.approvals.append(Approval(
            "agent_task", f"task:{task_id}", approved,
            details={"fixture_only": True},
        ))
        if not approved:
            task.status = TaskStatus.AWAITING_APPROVAL
            task.result = TaskResult(
                TaskStatus.AWAITING_APPROVAL,
                "Fixture research dispatch was not approved.",
            )
            manager.save_managed_task(task)
            denied_record = manager.load_managed_task(task_id)
            print(json.dumps({
                "status": "denied",
                "task_id": task_id,
                "task_state_directory": str(persistence_root),
                "backend_calls": backend.calls,
                "saved_task_status": denied_record.status.value,
                "saved_result_status": denied_record.result.status.value if denied_record.result else None,
                "fixture_only": True,
            }, ensure_ascii=False, indent=2))
            orchestrator.close()
            return 2
    try:
        result = adapter.submit_task(AgentTaskRequest(
            "Summarize the public fixture and cite it.", task_id=task_id,
        ))
    except ResearchPermissionDenied as error:
        print(json.dumps({
            "status": "denied",
            "operation": error.operation,
            "access_log": error.access_log,
            "backend_calls": backend.calls,
            "fixture_only": True,
        }, ensure_ascii=False, indent=2))
        if orchestrator is not None:
            orchestrator.close()
        return 2
    result = adapter.get_result(task_id)
    if orchestrator is not None:
        task = orchestrator.get_task(task_id)
        task.status = TaskStatus.RUNNING
        manager.save_managed_task(task)
        saved = orchestrator._store_agent_result(
            task_id, adapter, result, handoff=None,
            dispatch_id="fixture-demo",
        )
        # Reopen via a fresh repository and the same authorized TaskManager read path.
        manager = TaskManager(
            TaskRepository(persistence_root),
            permission_manager=permissions,
            authorization_root=persistence_root,
            legacy_projection=False,
        )
        reopened = manager.load_managed_task(task_id)
        result = adapter.get_result(task_id)
        history = {
            "task_id": reopened.task_id,
            "status": reopened.status.value,
            "result": reopened.result.to_dict(),
            "result_metadata": reopened.metadata.get("agent_result_metadata", {}),
        }
        orchestrator.close()
    else:
        history = None
    print(json.dumps({
        "status": result.status,
        "task_id": task_id,
        "summary": result.summary,
        "citations": list(result.evidence),
        "access_log": result.metadata["access_log"],
        "backend_calls": backend.calls,
        "fixture_only": True,
        "task_state_directory": str(persistence_root) if persistence_root else None,
        "saved_history": history,
    }, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline fixture-only AARAN public research demo.")
    parser.add_argument(
        "--persist-fixture", action="store_true",
        help="save this synthetic task under a new temporary TaskState directory",
    )
    arguments = parser.parse_args(argv)
    return run_demo(persist_fixture=arguments.persist_fixture)


if __name__ == "__main__":
    raise SystemExit(main())
