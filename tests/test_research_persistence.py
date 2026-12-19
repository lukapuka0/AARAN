import json
import tempfile
import unittest
from pathlib import Path

from aaran.domain.models import Task, TaskResult, TaskStatus
from aaran.tasks import TaskManager, TaskRepository
from security import PermissionManager


class ResearchHistoryPersistenceTests(unittest.TestCase):
    def test_research_report_round_trips_through_task_store_to_cli_history(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "TaskState"
            permissions = PermissionManager(mode="autonomous")
            writer = TaskManager(
                TaskRepository(root), permission_manager=permissions,
                authorization_root=root, legacy_projection=False,
            )
            for task_id, source_id in (
                ("research-one", "fixture-one"),
                ("research-two", "fixture-two"),
            ):
                evidence = [{
                    "source_id": source_id,
                    "url": f"https://example.test/{source_id}",
                    "title": "Public fixture",
                }]
                access_log = [{
                    "operation": "fetch",
                    "target": evidence[0]["url"],
                    "outcome": "succeeded",
                    "source_id": source_id,
                }]
                task = Task(
                    task_id=task_id,
                    goal="Fixture research objective",
                    steps=[],
                    status=TaskStatus.COMPLETED,
                    result=TaskResult(TaskStatus.COMPLETED, "Fixture-cited report", evidence),
                    metadata={
                        "agent_id": "offline_research_demo",
                        "agent_result_metadata": {
                            "citations": evidence,
                            "access_log": access_log,
                            "fixture_only": True,
                        },
                    },
                )
                writer.save_managed_task(task)

            # Reopen through the normal authorized TaskManager read path.
            reader = TaskManager(
                TaskRepository(root), permission_manager=permissions,
                authorization_root=root, legacy_projection=False,
            )

            class ReadOnlyOrchestrator:
                def get_task(self, task_id):
                    task = reader.load_managed_task(task_id)
                    if task is None:
                        raise KeyError(task_id)
                    return task

            from agent import AARANAgent
            application = object.__new__(AARANAgent)
            application.task_orchestrator = ReadOnlyOrchestrator()
            first = json.loads(application.agent_task_history("research-one"))
            second = json.loads(application.agent_task_history("research-two"))
            self.assertEqual(first["result"]["evidence"][0]["source_id"], "fixture-one")
            self.assertEqual(first["result_metadata"]["access_log"][0]["source_id"], "fixture-one")
            self.assertEqual(second["result_metadata"]["access_log"][0]["source_id"], "fixture-two")
            self.assertNotEqual(first["task_id"], second["task_id"])


if __name__ == "__main__":
    unittest.main()
