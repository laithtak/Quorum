# ADR 003 · Reserve at the provider boundary

Accepted for item 05.

A round-level estimate cannot see cache hits, judge repairs, fallback pricing
or charged failures. Independent adapter counters can each admit the same
remaining dollar. Serializing an entire run would sacrifice parallelism.

Let the run own a synchronous single-loop ledger. Count logical calls before
middleware and reserve each cache miss inside Dispatch after acquiring a
permit. Admit the circuit after reservation and mark dispatch immediately
before the provider await. Reconcile in cleanup even on cancellation. Keep
unresolved amounts unavailable. Separate reliability signals from local
admission failures.

This favors conservative rejection over speculative reuse and requires every
trusted extension to call scoped counselors. Direct adapter calls are outside
this contract. A future distributed scheduler will require durable atomic
coordination. See [resource management](../architecture/resource-management.md).
