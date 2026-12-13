# RFC 01 · Adaptive inference with independent verification

Proposed for review. No new runtime guarantees in this change.

## Run contract

Keep existing entry points as adapters. Give every invocation a fresh run ID,
request correlation ID, immutable policy snapshot and a session history
snapshot. Never put provider credentials in either snapshot. A single async
coordinator owns mutations and emits ordered events with run ID, sequence,
schema version, stage and timestamp. Use monotonic elapsed time for deadlines.
A result collector and a streaming subscriber consume the same execution.

```mermaid
flowchart TD
  Admission --> Route
  Route --> Reserve
  Reserve -->|allowed| Execute
  Execute -->|successful candidates| Assess
  Assess -->|more evidence needed and affordable| Reserve
  Assess --> Synthesize
  Synthesize --> Verify
  Verify --> Record
  Reserve -->|limit reached| Record
  Execute -->|no usable result| Record
```

Pending progresses through routing and execution. Deliberation may loop within
limits. Synthesis and verification are policy dependent. Finish once with
completed, partial, abstained, budget exhausted, cancelled or failed.
A terminal event freezes the record. Cancel outstanding tasks and reconcile
charges even if delivery fails. Serialize initial same-session writes and
reject stale revisions when durable storage arrives.

## Decisions under constraints

Filter models by tenant permissions, privacy, availability, capabilities and
context first. Rank eligible candidates by the requested objective with
stable tie breaking. Record exclusions, input estimates and policy version.
Start with a single eligible model for low-risk tasks. Escalate only for a
recorded reason such as a failed deterministic check. Require bounded attempts
and reserve for every retry, judge and synthesis call before scheduling.
Unknown price under a strict monetary cap makes a model ineligible. Actual
billing may differ. Preserve unknown usage explicitly.

Track proposals and critiques separately from errors. A validated judge may
stop discussion. Independently map final claims to source IDs and excerpts,
check citations and record contradictions. Treat source text as data with no
tool authority. Missing required support leads to abstention or human review.
Agreement, evidence coverage and calibrated probability are separate fields.

## Rollout and validation

Start in process with bounded queues. Add PostgreSQL for durable records and
tenant-scoped idempotency. Introduce workers only after recovery tests justify
them. Use bounded event replay with explicit gaps. Export traces by run and
aggregate metrics without prompts or run IDs as labels. Keep the service
private until authorization, endpoint restrictions and quotas pass tests.

Compare each protocol to single-model baselines with identical access,
cost ceilings and deadlines. Capture per-case raw outputs on synthetic data,
versions, seeds, environment, latency, calls, cost and failures. Report
paired correctness changes, false consensus and abstentions before changing
defaults. Keep calibration data separate. See [delivery gates](../roadmap.md).

## Implementation boundary for item 02

The [single-run pipeline](execution.md) implements fixed and consensus loops,
bounded event history, cancellation and revision-checked memory. Routing,
durable storage and verification remain proposals. In-process
memory accepts the first successful commit and rejects stale writers.

Item 03 integrates [structured assessment](consensus.md) into the round
loop and final synthesis. A completed run can have unresolved disagreement.
Verification, calibrated confidence and evidence remain independent future work.

## Provider boundary in item 04

[Dispatch](provider-resilience.md) wraps one logical model call with bounded
transport recovery and per-attempt reconciliation. Item 05 adds a [request ledger](resource-management.md)
inside this boundary. Cache hits count as logical work. Every transport
including recovery needs a separate reservation. The run coordinator bounds
stage duration and owns the terminal outcome. Item 06 will replay fixed
inputs against equivalent limits and capture quality, cost and elapsed time.
