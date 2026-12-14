# Quorum 2.0 delivery plan

01 merged in [PR #2](https://github.com/laithtak/Quorum/pull/2). 02 merged in [PR #3](https://github.com/laithtak/Quorum/pull/3). 03 merged in [PR #4](https://github.com/laithtak/Quorum/pull/4). Item 04 merged in [PR #6](https://github.com/laithtak/Quorum/pull/6) after the security boundary in [PR #5](https://github.com/laithtak/Quorum/pull/5). Item 05 merged in [PR #7](https://github.com/laithtak/Quorum/pull/7). Item 06 is under review. See the
[audit](audits/repository-audit.md), [current design](architecture/current-state.md),
[RFC](architecture/target-state.md), [run ownership](adr/001-run-ownership.md)
and [agreement decision](adr/002-agreement.md).

## Item 02 evidence

The [execution contract](architecture/execution.md) is exercised in
council-ai/tests/test_execution.py and test_execution_adapters.py. Local
Python 3.12 coverage reached 99% in execution.py and 98% in orchestrator.py.


## Item 03 evidence

[Structured consensus](architecture/consensus.md) adds validated judge
reports, candidate provenance and explicit stopping. On Python 3.12 the
suite grew from 89 to 145 passing tests and statement coverage from 83%
to 86%. Seven synthetic regression cases are inputs for item 06, with no
accuracy claim.

## Item 04 evidence

[Provider resilience](architecture/provider-resilience.md) adds typed attempt
records, bounded recovery, opt-in fallback, circuit state and usage reconciliation.
Python 3.12 local tests grew from 145 to 192, with SDK statement coverage
from 86% to 91%. A separate integration tree including [PR #5](https://github.com/laithtak/Quorum/pull/5)
passed 202 tests. The [ten synthetic cases](../benchmarks/fixtures/provider-reliability-v1.json)
are regression inputs, not production availability measurements.

## Item 05 evidence

[Resource admission](architecture/resource-management.md) and [ADR 003](adr/003-resource-admission.md)
cover concurrent reservations, context, deadlines, incomplete charges and
provenance on exhaustion. Replay [ten offline cases](../benchmarks/fixtures/resources-v1.json)
with tests/test_resources.py. The Python 3.12 suite grew from 202 to 272 passing tests
and statement coverage from 91% to 93%. No quality or invoice accuracy claim follows.

## Item 06 evidence

[Quorum Bench](../benchmarks/README.md) runs eight strategies over seven
scripted scenarios and 20 independent operational replays. The 76 predictions
exercise 27 invariant checks. The Python 3.12 suite grew from 272 to 320
passing tests and statement coverage from 93% to 94%.

**Next is item 07, controlled deliberation protocols.** Begin with paired
comparisons under the [scientific decision gate](benchmark-methodology.md).
No live evidence supports a protocol change yet.

## P0 deployment gate · pulled forward from 16

Keep REST and WebSocket services confined to trusted environments. Block
external deployment until tests verify server-only credential forwarding to
approved destinations, rejection of untrusted endpoints, SSRF defenses and
outbound network restrictions, session authorization, config redaction,
cache isolation by tenant and provider settings, restricted CORS and socket
origins. Session IDs and local cache scopes alone do not satisfy this gate.

## Dependencies

```mermaid
flowchart TD
  A[01 Audit] --> B[02 Run contracts]
  B --> C[03 Consensus]
  B --> D[04 Failures and usage]
  D --> E[05 Limits]
  E --> F[06 Bench]
  C --> F
  F --> G[07 Protocols and 08 routing]
  F --> H[09 Evidence]
  G --> I[10 Stopping]
  H --> I
  E --> J[11 Storage and 12 recovery]
  J --> K[13 Streaming and 14 telemetry]
  K --> L[15 API and 16 governance]
  I --> M[17 Policy example]
  L --> M
  M --> N[18 Dashboard]
  N --> O[19 Packaging and 20 release gates]
```

Numbers identify planned changes, not GitHub PR numbers. Each row needs
tests and migration notes before merge. Keep deployment private. Before
exposing any existing routes, bring forward the endpoint and access
restrictions from 16. Before tagging anything, resolve the name in 19.

| Stage | Item | Acceptance evidence |
|---|---|---|
| Foundation | 01 Audit | Baseline, decisions and linked delivery plan reviewed |
| | 02 Run contracts | Fake execution rejects illegal transitions and duplicate termination, concurrent runs isolate IDs and counters |
| | 03 Consensus | Schema rejects ambiguous replies and retains dissent |
| | 04 Providers | Inject timeouts and rate limits, exclude failed turns and reconcile per-call usage |
| | 05 Limits | Race reservations for the last available call, reject overflow and cancel at deadline |
| | 06 Bench | Replay synthetic cases against single, vote and fixed-round baselines with raw predictions and version manifest |
| Intelligence | 07 Protocols | Compare independent proposals, blind review, self-consistency, critique, debate and synthesis under equal limits |
| | 08 Routing | Explain deterministic eligibility, price, latency, quality and fallback choices |
| | 09 Evidence | Trace claims to excerpts and reject unsupported citations |
| | 10 Stopping | Measure abstention, false consensus and calibration on held-out cases |
| Infrastructure | 11 Persistence | Test PostgreSQL upgrades, tenant scoping and idempotent writes |
| | 12 Recovery | Demonstrate restart and deduplication before adding Redis or workers |
| | 13 Streaming | Test first provider delta, reconnect gaps, disconnect and final result parity |
| | 14 Observe | Correlate traces and bounded metrics without sensitive payloads |
| | 15 API | Contract test versioned runs, status, results, cancellation and compatibility |
| Enterprise | 16 Governance | Deny unauthorized access across tenants, enforce quotas, redact configuration and constrain egress |
| | 17 Policy review | Synthetic document produces cited findings and escalates unresolved claims |
| | 18 Dashboard | Exercise live timeline, evidence, failure and cost views against the API |
| Release | 19 Distribution | Verify distinct name, clean install, legacy imports, containers and keyless demo |
| | 20 Validation | Publish reproducible comparisons and negative findings subject to budget approval |

Release requires at least 500 approved evaluation samples, 85% meaningful
core coverage, passing SDK/API/UI pipelines and a documented 100-session
workload with latency, errors and resource use. Require recovery, cancellation,
tenant isolation, telemetry and migration checks. No release gate is certified here.
