# ADR 001 · A single owner for run state

Proposed. The web store reuses orchestrators. Resetting counters on shared
counselors can erase another request's charges. Locking the whole orchestrator
would serialize unrelated work and leave two execution loops to maintain.

Move counters, deadlines, policy snapshots and event sequence into a per-run
context. Have concurrent tasks return typed outcomes to one coordinator.
Reuse only concurrency-safe provider clients. Commit memory once per accepted
session revision. Keep existing return types through adapters.

This requires explicit event ordering and cleanup. Before switching defaults,
interleave two fake runs, cancel one and assert independent usage, no late
memory write and exactly one terminal event each.

## Item 02 implementation

The [run contract](../architecture/execution.md) uses optimistic revision
checks in one event loop. This avoids holding a session lock across provider
work or client consumption. Competing runs can incur charges before a stale
write is rejected. Deadlines and durable revision checks remain future work.
