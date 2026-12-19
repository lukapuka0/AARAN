# TaskState broker protocol, Milestone 3

This milestone adds a versioned message schema and an injected client adapter.
It does not implement a server, Windows service, named pipe, identity, ACL,
installation, or migration. The filesystem TaskRepository remains the
application default. The client can be selected by application composition
later and implements the same TaskStore methods as the local backend.

## Wire contract

Messages are UTF-8 JSON objects with a 1 MiB encoded-message cap and a 900,000
byte cap for one serialized task. Protocol version is {"major": 1,
"minor": 0}. A major mismatch and a minor version newer than the
implementation are rejected. Minor revisions must remain backward compatible.
Unknown fields are rejected so an unsupported operation cannot be interpreted
as a path-bearing request.

The only operations are create_task, read_task, update_task, and list_tasks.
Create carries one existing AARAN Task object; read carries one validated task
ID; update carries a Task and positive expected revision that must equal its
revision; list carries include_completed. No filesystem path, arbitrary
filename, or generic read/write operation exists. Existing task serialization
is retained.

Each request has a request ID matching [A-Za-z0-9_-]{1,100}. Create/update
receipts are keyed to the task and request ID and must obey the TaskStore's
bounded receipt contract: while retained, the same request and payload returns
its original receipt; a different payload conflicts. If a receipt has expired,
the peer must report conflict or uncertain outcome rather than repeat a
mutation. The client never retries a mutation. After timeout, disconnect, or
an invalid response to a mutation, it raises BrokerOutcomeUncertainError
carrying the request and task IDs. The caller must inspect/reconcile; it must
not issue a new request automatically.

The protocol has typed TaskStore errors for authentication rejection,
malformed requests, incompatible versions, missing/duplicate tasks, request
reuse, revision conflict, persistence failure, unavailable broker, read
timeout, and uncertain mutation outcome. Error messages are bounded and the
client does not surface raw transport exceptions to normal callers.

## Client boundary

TaskStoreBrokerClient depends only on BrokerTransport.exchange(bytes,
timeout=...) and exposes create/read/update/list/recover operations. It has no
PermissionManager. TaskManager and AgentTaskOrchestrator continue to own
application authorization and approvals before calling the store. Agent or
model metadata cannot authenticate a broker client or grant storage access.

The injected transport must eventually authenticate the server and client;
this milestone's fake transport is test-only and is not a security mechanism.
No production transport is supplied. Until one is implemented and reviewed,
the broker client must not be configured in the application.

## Intended Windows boundary (not implemented)

The eventual broker should use a local-only named pipe with a DACL granting
connect rights only to the dedicated trusted AARAN orchestrator identity and
the broker service identity. It must impersonate each connecting client and
compare the authenticated token SID to the configured orchestrator SID,
explicitly rejecting the local-agent/sandbox SID, remote clients, and
unexpected tokens. The broker should authenticate its own endpoint to the
client and constrain each connection to the typed protocol. The service opens
only its configured TaskState root; the client never supplies a path.

This does not protect against a malicious process running with the same
interactive user's token if that token is permitted to act as the orchestrator.
The final deployment must use a distinct orchestrator identity or another
independently enforced host boundary and test impersonation, DACLs, peer
validation, replay, and disconnect behavior. Named-pipe authentication,
service lifecycle, ACLs, and host hardening are unresolved later milestones.
