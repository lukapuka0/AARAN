"""TaskStore interface, filesystem compatibility, and receipt conformance tests."""

from copy import deepcopy
import tempfile
import threading
import unittest
from pathlib import Path

from aaran.domain.models import Task, TaskResult, TaskStatus, TaskStep
from aaran.tasks import (
    TaskManager,
    TaskOutcomeUncertainError,
    TaskPersistenceError,
    TaskRequestConflictError,
    TaskRevisionConflictError,
    TaskStore,
    TaskStoreUnavailableError,
    TaskRepository,
)
from aaran.tasks.testing import FakeTaskStore
from security import PermissionManager


class TaskStoreConformanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def stores(self):
        return (TaskRepository(self.root / "filesystem"), FakeTaskStore())

    @staticmethod
    def make_task(task_id="contract-1"):
        task = Task(
            task_id=task_id,
            goal="preserve all task history",
            steps=[TaskStep(1, "one")],
            status=TaskStatus.RUNNING,
            result=TaskResult(TaskStatus.RUNNING, "in progress"),
            context={"handoff": "context"},
            progress=[{"event_type": "progress", "payload": {"n": 1}}],
            artifacts=[{"name": "artifact.txt", "kind": "file"}],
            handoffs=[{"agent_id": "first", "task_id": task_id}],
            agent_runs=[{"agent_id": "first", "status": "running"}],
        )
        return task

    def test_create_read_update_and_list_preserve_ids_schema_and_history(self):
        for index, store in enumerate(self.stores()):
            with self.subTest(store=type(store).__name__):
                self.assertIsInstance(store, TaskStore)
                original = self.make_task(f"contract-{index}")
                stored = store.create(original, request_id=f"create-{index}").task
                loaded = store.read(original.task_id)
                self.assertEqual(loaded.task_id, original.task_id)
                self.assertEqual(loaded.revision, 1)
                self.assertEqual(loaded.context, original.context)
                self.assertEqual(loaded.progress, original.progress)
                self.assertEqual(loaded.result.summary, original.result.summary)
                self.assertEqual(loaded.artifacts, original.artifacts)
                self.assertEqual(loaded.handoffs, original.handoffs)
                self.assertEqual(loaded.agent_runs, original.agent_runs)

                snapshot = deepcopy(loaded)
                snapshot.status = TaskStatus.PAUSED
                snapshot.progress.append({"event_type": "paused"})
                updated = store.update(
                    snapshot, expected_revision=1, request_id=f"update-{index}"
                ).task
                self.assertEqual(updated.revision, 2)
                self.assertEqual(store.read(original.task_id).status, TaskStatus.PAUSED)
                self.assertEqual([item.task_id for item in store.list_tasks()], [original.task_id])

    def test_duplicate_create_and_update_return_original_receipt_without_mutation(self):
        for index, store in enumerate(self.stores()):
            with self.subTest(store=type(store).__name__):
                task = self.make_task(f"receipt-{index}")
                create_request = deepcopy(task)
                first_create = store.create(task, request_id=f"create-{index}")
                duplicate_create = store.create(create_request, request_id=f"create-{index}")
                self.assertEqual(duplicate_create.revision, first_create.revision)
                self.assertEqual(duplicate_create.task.to_dict(), first_create.task.to_dict())

                update_request = deepcopy(first_create.task)
                update_request.status = TaskStatus.PAUSED
                original_update_request = deepcopy(update_request)
                update_request_id = f"update-{index}"
                first_update = store.update(
                    update_request, expected_revision=1, request_id=update_request_id
                )
                duplicate_update = store.update(
                    original_update_request, expected_revision=1,
                    request_id=update_request_id,
                )
                self.assertEqual(duplicate_update.revision, first_update.revision)
                self.assertEqual(duplicate_update.task.to_dict(), first_update.task.to_dict())
                self.assertEqual(store.read(task.task_id).revision, 2)

    def test_request_id_reuse_and_expired_receipts_fail_closed(self):
        repository = TaskRepository(self.root / "receipt-expiry")
        repository.RECEIPT_LIMIT = 1
        task = self.make_task("receipt-expiry")
        repository.create(task, request_id="create")
        first_update = deepcopy(repository.read(task.task_id))
        first_update.status = TaskStatus.PAUSED
        original_first_update = deepcopy(first_update)
        repository.update(first_update, expected_revision=1, request_id="old-update")
        second_update = deepcopy(repository.read(task.task_id))
        second_update.status = TaskStatus.FAILED
        original_second_update = deepcopy(second_update)
        repository.update(second_update, expected_revision=2, request_id="new-update")

        with self.assertRaises(TaskRevisionConflictError):
            repository.update(
                original_first_update, expected_revision=1, request_id="old-update"
            )
        reused = deepcopy(original_second_update)
        reused.goal = "different payload"
        with self.assertRaises(TaskRequestConflictError):
            repository.update(reused, expected_revision=2, request_id="new-update")

    def test_single_lost_receipt_revision_is_reported_as_uncertain_not_repeated(self):
        repository = TaskRepository(self.root / "uncertain")
        task = self.make_task("uncertain-1")
        repository.create(task, request_id="create-uncertain")
        changed = deepcopy(repository.read(task.task_id))
        changed.status = TaskStatus.PAUSED
        retry = deepcopy(changed)
        repository.update(changed, expected_revision=1, request_id="committed-update")
        receipt_file = repository.receipt_path(task.task_id)
        receipt_file.unlink()
        with self.assertRaises(TaskOutcomeUncertainError):
            repository.update(retry, expected_revision=1, request_id="committed-update")
        self.assertEqual(repository.read(task.task_id).revision, 2)

    def test_concurrent_updates_produce_one_commit_and_one_revision_conflict(self):
        repository = TaskRepository(self.root / "concurrent")
        task = self.make_task("concurrent-1")
        repository.create(task, request_id="create-concurrent")
        barrier = threading.Barrier(2)
        outcomes = []

        def update(status, request_id):
            candidate = deepcopy(repository.read(task.task_id))
            candidate.status = status
            barrier.wait()
            try:
                repository.update(candidate, expected_revision=1, request_id=request_id)
                outcomes.append("committed")
            except TaskRevisionConflictError:
                outcomes.append("conflict")

        threads = [
            threading.Thread(target=update, args=(TaskStatus.PAUSED, "concurrent-a")),
            threading.Thread(target=update, args=(TaskStatus.FAILED, "concurrent-b")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertCountEqual(outcomes, ["committed", "conflict"])
        self.assertEqual(repository.read(task.task_id).revision, 2)

    def test_task_manager_selects_current_by_domain_timestamp(self):
        store = FakeTaskStore()
        first = self.make_task("current-old")
        first.updated_at = "2026-01-01T00:00:00+00:00"
        second = self.make_task("current-new")
        second.updated_at = "2026-02-01T00:00:00+00:00"
        store.create(first, request_id="current-create-a")
        store.create(second, request_id="current-create-b")
        manager = TaskManager(
            store, permission_manager=PermissionManager(mode="autonomous"),
            authorization_root=self.root, legacy_projection=False,
        )
        self.assertEqual(manager.select_current_task().task_id, "current-new")
        self.assertEqual(manager.select_current_task("current-old").task_id, "current-old")

    def test_unavailable_backend_error_is_typed_at_the_interface_boundary(self):
        class Unavailable(FakeTaskStore):
            def create(self, task, *, request_id):
                raise TaskStoreUnavailableError("store unavailable")

        task = self.make_task("unavailable-1")
        manager = TaskManager(
            Unavailable(), permission_manager=PermissionManager(mode="autonomous"),
            authorization_root=self.root, legacy_projection=False,
        )
        with self.assertRaises(TaskStoreUnavailableError):
            manager.save_managed_task(task, request_id="unavailable-request")

    def test_task_store_has_no_permission_manager_and_manager_requires_one(self):
        store = TaskRepository(self.root / "separation")
        self.assertFalse(hasattr(store, "permission_manager"))
        with self.assertRaisesRegex(ValueError, "PermissionManager"):
            TaskManager(store, authorization_root=self.root, legacy_projection=False)

    def test_persistence_failure_type_exposes_uncertain_outcome_flag(self):
        error = TaskPersistenceError("commit response lost", outcome_uncertain=True)
        self.assertTrue(error.outcome_uncertain)


if __name__ == "__main__":
    unittest.main()
