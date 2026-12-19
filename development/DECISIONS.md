# Decisions

- **D-001: GitHub-backed coordination.** Use owner-accepted queue state
  on `main` and exact PR refs for proposals and evidence. Alternatives
  were copying messages between chats or treating mutable comments as state.
  Git history is traceable and provider-neutral; the tradeoff is human
  merge authority and authentication for each participating tool.
- **D-002: One writer per task branch.** Use Git's create-only branch
  operation for the initial claim. An existence check alone races; a
  shared lock file edited without a branch precondition also races.
  Reassignment is explicit, not lease-based or triggered by inactivity.
- **D-003: Keep review separate from execution.** Bind review to exact
  verification evidence, retain independent authorization and keep
  execution/apply disabled. A test pass is not approval to run anything.
