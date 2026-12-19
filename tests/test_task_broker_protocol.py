"""Protocol and TaskStore client tests using only in-process fake transports."""

import json
import unittest
from copy import deepcopy

from aaran.domain.models import Task, TaskResult, TaskStatus, TaskStep
from aaran.tasks import (
    BrokerAuthenticationError,
    BrokerMalformedRequestError,
    BrokerOperation,
    BrokerOutcomeUncertainError,
    BrokerProtocolError,
    BrokerProtocolResponseError,
    BrokerRequest,
    BrokerResponse,
    BrokerTimeoutError,
    TaskAlreadyExistsError,
    TaskRequestConflictError,
    TaskRevisionConflictError,
    TaskStore,
    TaskStoreBrokerClient,
    TaskStoreUnavailableError,
    UnsupportedBrokerVersionError,
)
from aaran.tasks.broker_protocol import MAX_MESSAGE_BYTES, MAX_TASK_BYTES, PROTOCOL_MAJOR
from aaran.tasks.testing import FakeBrokerTransport, FakeTaskStore
from aaran.tasks import TaskManager
from security import PermissionManager


def make_task(task_id="wire-task"):
    return Task(
        task_id=task_id,
        goal="exercise the path-free broker protocol",
        steps=[TaskStep(1, "persist"), TaskStep(2, "read")],
        result=TaskResult(TaskStatus.RUNNING, "working"),
        status=TaskStatus.RUNNING,
        context={"source": "test"},
        progress=[{"event_type": "started"}],
        artifacts=[{"name": "output.txt", "kind": "file"}],
        handoffs=[{"task_id": task_id, "agent_id": "fake"}],
        agent_runs=[{"agent_id": "fake", "status": "running"}],
    )


class BrokerProtocolTests(unittest.TestCase):
    def test_round_trip_each_typed_operation(self):
        task = make_task()
        requests = [
            BrokerRequest("create-1", BrokerOperation.CREATE, task=task),
            BrokerRequest("read-1", BrokerOperation.READ, task_id=task.task_id),
            BrokerRequest(
                "update-1", BrokerOperation.UPDATE,
                task=Task.from_dict({**task.to_dict(), "revision": 1}),
                expected_revision=1,
            ),
            BrokerRequest(
                "list-1", BrokerOperation.LIST, include_completed=False
            ),
        ]
        for request in requests:
            with self.subTest(operation=request.operation):
                decoded = BrokerRequest.from_bytes(request.to_bytes())
                self.assertEqual(decoded.operation, request.operation)
                self.assertEqual(decoded.request_id, request.request_id)

    def test_rejects_unsupported_operation_arbitrary_path_and_extra_fields(self):
        base = {
            "version": {"major": 1, "minor": 0},
            "request_id": "request-1",
            "operation": "delete_file",
            "path": "C:/outside.txt",
        }
        with self.assertRaises(BrokerProtocolError):
            BrokerRequest.from_bytes(json.dumps(base))
        with self.assertRaises(BrokerProtocolError):
            BrokerRequest.from_bytes(json.dumps({
                "version": {"major": 1, "minor": 0},
                "request_id": "read-1",
                "operation": "read_task",
                "task_id": "valid-1",
                "path": "C:/outside.txt",
            }))

    def test_rejects_bad_versions_and_accepts_supported_minor(self):
        request = BrokerRequest("read-1", BrokerOperation.READ, task_id="task-1")
        body = json.loads(request.to_bytes())
        body["version"]["minor"] = 0
        self.assertEqual(BrokerRequest.from_bytes(json.dumps(body)).minor, 0)
        body["version"]["major"] = PROTOCOL_MAJOR + 1
        with self.assertRaises(UnsupportedBrokerVersionError):
            BrokerRequest.from_bytes(json.dumps(body))
        body["version"] = {"major": PROTOCOL_MAJOR, "minor": 1}
        with self.assertRaises(UnsupportedBrokerVersionError):
            BrokerRequest.from_bytes(json.dumps(body))

    def test_rejects_malformed_oversized_and_non_utf8_payloads(self):
        with self.assertRaises(BrokerProtocolError):
            BrokerRequest.from_bytes(b"{bad json")
        with self.assertRaises(BrokerProtocolError):
            BrokerRequest.from_bytes(b"x" * (MAX_MESSAGE_BYTES + 1))
        with self.assertRaises(BrokerProtocolError):
            BrokerRequest.from_bytes(b"\xff")

    def test_rejects_oversized_task_payload(self):
        task = make_task()
        task.context["large"] = "x" * (MAX_TASK_BYTES + 1)
        with self.assertRaises(BrokerProtocolError):
            BrokerRequest("create-1", BrokerOperation.CREATE, task=task).to_bytes()

    def test_rejects_invalid_ids_revisions_and_operation_field_combinations(self):
        for value in ("../escape", "", "x" * 101, "bad space"):
            with self.subTest(task_id=value):
                request = BrokerRequest("read-1", BrokerOperation.READ, task_id=value)
                with self.assertRaises(BrokerProtocolError):
                    request.to_bytes()
        with self.assertRaises(BrokerProtocolError):
            BrokerRequest("bad request", BrokerOperation.READ, task_id="valid").to_bytes()
        task = make_task()
        task.revision = 1
        with self.assertRaises(BrokerProtocolError):
            BrokerRequest("update-1", BrokerOperation.UPDATE, task=task, expected_revision=0).to_bytes()
        with self.assertRaises(BrokerProtocolError):
            BrokerRequest("list-1", BrokerOperation.LIST, include_completed=True, task_id="extra").to_bytes()

    def test_response_rejects_mismatched_request_and_unknown_fields(self):
        response = BrokerResponse("request-1", result=None).to_bytes()
        self.assertIsNone(BrokerResponse.from_bytes(response, expected_request_id="request-1").result)
        with self.assertRaises(BrokerProtocolError):
            BrokerResponse.from_bytes(response, expected_request_id="other")
        body = json.loads(response)
        body["path"] = "C:/not-allowed"
        with self.assertRaises(BrokerProtocolError):
            BrokerResponse.from_bytes(json.dumps(body))


class BrokerClientTests(unittest.TestCase):
    def setUp(self):
        self.transport = FakeBrokerTransport()
        self.client = TaskStoreBrokerClient(self.transport)

    def test_client_is_task_store_compatible_and_preserves_task_history(self):
        self.assertIsInstance(self.client, TaskStore)
        task = make_task()
        created = self.client.create(task, request_id="create-wire")
        self.assertEqual(created.revision, 1)
        loaded = self.client.read(task.task_id)
        self.assertEqual(loaded.task_id, task.task_id)
        self.assertEqual(loaded.context, task.context)
        self.assertEqual(loaded.progress, task.progress)
        self.assertEqual(loaded.artifacts, task.artifacts)
        self.assertEqual(loaded.handoffs, task.handoffs)
        self.assertEqual(loaded.agent_runs, task.agent_runs)
        changed = deepcopy(loaded)
        changed.status = TaskStatus.PAUSED
        updated = self.client.update(changed, expected_revision=1, request_id="update-wire")
        self.assertEqual(updated.revision, 2)
        self.assertEqual([item.task_id for item in self.client.list_tasks()], [task.task_id])
        self.assertEqual(self.client.recover_unfinished()[0].status, TaskStatus.PAUSED)

    def test_duplicate_request_returns_original_receipt_and_reuse_conflicts(self):
        task = make_task()
        first = self.client.create(task, request_id="same-create")
        duplicate = self.client.create(deepcopy(task), request_id="same-create")
        self.assertEqual(duplicate.task.to_dict(), first.task.to_dict())
        changed = deepcopy(task)
        changed.goal = "different operation payload"
        with self.assertRaises(TaskRequestConflictError):
            self.client.create(changed, request_id="same-create")

    def test_revision_conflict_is_typed_and_does_not_mutate(self):
        task = make_task()
        self.client.create(task, request_id="create-revision")
        stale = deepcopy(self.client.read(task.task_id))
        stale.goal = "stale"
        current = deepcopy(self.client.read(task.task_id))
        current.status = TaskStatus.PAUSED
        self.client.update(current, expected_revision=1, request_id="advance-revision")
        current = deepcopy(self.client.read(task.task_id))
        current.status = TaskStatus.RUNNING
        self.client.update(current, expected_revision=2, request_id="advance-again")
        with self.assertRaises(TaskRevisionConflictError) as raised:
            self.client.update(stale, expected_revision=1, request_id="stale-update")
        self.assertEqual(raised.exception.expected_revision, 1)
        self.assertEqual(raised.exception.current_revision, 3)
        self.assertEqual(self.client.read(task.task_id).revision, 3)

    def test_expired_receipt_conflicts_without_repeating_update(self):
        store = FakeTaskStore()
        store.RECEIPT_LIMIT = 1
        client = TaskStoreBrokerClient(FakeBrokerTransport(store))
        task = make_task("receipt-expiry-wire")
        created = client.create(task, request_id="create-expiry")
        one = deepcopy(created.task)
        one.status = TaskStatus.PAUSED
        client.update(one, expected_revision=1, request_id="old-update")
        two = deepcopy(client.read(task.task_id))
        two.status = TaskStatus.FAILED
        client.update(two, expected_revision=2, request_id="new-update")
        with self.assertRaises(TaskRevisionConflictError):
            client.update(one, expected_revision=1, request_id="old-update")
        self.assertEqual(client.read(task.task_id).revision, 3)

    def test_invalid_request_is_rejected_before_transport(self):
        task = make_task("../escape")
        with self.assertRaises(BrokerMalformedRequestError):
            self.client.create(task, request_id="create-invalid")
        self.assertEqual(self.transport.calls, [])

    def test_permission_manager_stays_before_broker_access(self):
        manager = TaskManager(
            self.client,
            permission_manager=PermissionManager(mode="observe"),
            authorization_root="C:/AARAN-test-root",
            legacy_projection=False,
        )
        with self.assertRaises(PermissionError):
            manager.save_managed_task(make_task("permission-gated"))
        self.assertEqual(self.transport.calls, [])

    def test_authentication_failure_is_typed(self):
        client = TaskStoreBrokerClient(FakeBrokerTransport(authenticated=False))
        with self.assertRaises(BrokerAuthenticationError):
            client.read("existing-task")

    def test_read_timeout_and_disconnection_are_typed(self):
        class Broken:
            def __init__(self, error):
                self.error = error

            def exchange(self, payload, *, timeout):
                raise self.error

        with self.assertRaises(BrokerTimeoutError):
            TaskStoreBrokerClient(Broken(TimeoutError())).read("task-1")
        with self.assertRaises(TaskStoreUnavailableError):
            TaskStoreBrokerClient(Broken(ConnectionError())).list_tasks()

    def test_mutation_timeout_disconnect_and_bad_reply_are_uncertain_without_retry(self):
        class Broken:
            def __init__(self, result):
                self.result = result
                self.calls = 0

            def exchange(self, payload, *, timeout):
                self.calls += 1
                if isinstance(self.result, Exception):
                    raise self.result
                return self.result

        task = make_task("uncertain-wire")
        for failure in (TimeoutError(), ConnectionError(), b"not-json"):
            transport = Broken(failure)
            with self.subTest(failure=type(failure).__name__):
                with self.assertRaises(BrokerOutcomeUncertainError) as raised:
                    TaskStoreBrokerClient(transport).create(deepcopy(task), request_id="once-only")
                self.assertTrue(raised.exception.outcome_uncertain)
                self.assertEqual(raised.exception.request_id, "once-only")
                self.assertEqual(transport.calls, 1)

    def test_broker_unavailable_response_is_typed(self):
        class Unavailable:
            def exchange(self, payload, *, timeout):
                request = BrokerRequest.from_bytes(payload)
                return BrokerResponse(
                    request.request_id,
                    error={"code": "UNAVAILABLE", "message": "offline"},
                ).to_bytes()

        with self.assertRaises(TaskStoreUnavailableError):
            TaskStoreBrokerClient(Unavailable()).read("task-1")

    def test_unexpected_response_structure_fails_closed(self):
        class InvalidResponse:
            def exchange(self, payload, *, timeout):
                request = BrokerRequest.from_bytes(payload)
                return BrokerResponse(request.request_id, result={"unexpected": True}).to_bytes()

        with self.assertRaises(BrokerOutcomeUncertainError) as raised:
            TaskStoreBrokerClient(InvalidResponse()).create(make_task(), request_id="bad-result")
        self.assertTrue(raised.exception.outcome_uncertain)

    def test_failed_create_and_duplicate_id_are_reported(self):
        task = make_task()
        self.client.create(task, request_id="first-create")
        with self.assertRaises(TaskAlreadyExistsError):
            self.client.create(make_task(), request_id="second-create")
        with self.assertRaises(BrokerMalformedRequestError):
            self.client.read("bad/task")


if __name__ == "__main__":
    unittest.main()
