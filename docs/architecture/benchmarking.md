# Benchmark architecture · item 06

The installed council.bench package uses Pydantic and standard-library
statistics. CLI examples and fixture inputs are in the [source tree](../../benchmarks/README.md).

```mermaid
flowchart TD
    Config[Validate experiment and local snapshot] --> Plan[Seeded selection and trial identities]
    Plan --> Ledger[Allocate experiment ceilings]
    Ledger --> Resume{Checkpoint exists?}
    Resume -->|Completed| Join[Join by case and repetition]
    Resume -->|Pending| Hold[Mark interrupted and retain allowance]
    Hold --> Join
    Resume -->|New| Slot[Persist pending trial]
    Slot --> Strategy[Protocol receives stimulus only]
    Strategy --> Engine[Run and provider admission]
    Engine --> Evaluate[Score terminal result]
    Plan -->|Reference only| Evaluate
    Evaluate --> Save[Atomic checkpoint and JSONL]
    Save --> Join
    Join --> Report[Summaries and paired comparisons]
```

## Interfaces and trust

- data.py validates Experiment, Case and Stimulus. Extend dataset() with a
  local adapter. Only public task text and synthetic provider scripts cross
  into strategies. References, expected resource maps, evidence and case
  metadata stay on the scoring side.
- strategies.py selects a panel and synthesis engine. New protocols must
  keep the scoped counselor and Dispatch path. No reply cache is installed.
  Production cache identity now distinguishes history eligibility and a
  cache hit rechecks expiry before acceptance.
- prediction.py evaluates after collection and snapshots the execution
  record without raw exception messages, secrets or endpoints. The manifest
  supplies model settings and pricing. Attempt details distinguish reported,
  estimated, billed and unknown usage. The record includes the final decision,
  initial candidate IDs, source of the answer and run ID.
- runner.py uses a fixed worker count. Plan order is input, repetition,
  strategy. Local preallocation assigns the entire per-trial attempt and
  optional USD ceiling in that order. On insufficient remaining headroom the
  remaining suffix is skipped and recorded. No allowance is reclaimed, even
  from cheap successes. Synthetic fault suites retain their own policies with
  an eight-attempt safety ceiling. They are separate from quality comparisons.
- report.py validates manifest and prediction checksums, groups comparable
  rows, resamples cases and writes JSON, CSV and Markdown. Comparison is
  intentionally scoped to one manifest. Change a protocol or evaluator by
  bumping its version, adding tests and starting a fresh output directory.

## Operational boundaries

The deadline starts after validation and before client construction. Each
run receives the earlier of its own monotonic cutoff and the experiment
cutoff. Saved timestamps account for downtime on resume. Already dispatched
work may still be billed. A detected trial cost excess stops further scheduling.
No local admission mechanism can guarantee an external invoice. Uncooperative
cleanup, synchronous reporting and disk writes can exceed nominal deadlines.

One POSIX advisory lock protects the output directory. Before dispatch write
a pending checkpoint, then atomically replace it with a checksummed result
and append a JSONL line. Resume rebuilds the stream in plan order. A pending
trial becomes interrupted with incomplete accounting and its USD allowance
held. It is never automatically reissued. Cancellation drains workers.
Use a durable local disk. Checksums detect accidental changes and do not
authenticate untrusted artifacts. No distributed locking, machine failure
guarantees or automatic retries of incomplete predictions. The current runner
holds the snapshot and results in memory and limits plans to 100,000 trials.

The experiment identity hashes config, dataset, SDK sources, Git state,
versions, hardware and execution conditions. Trial IDs also bind case,
strategy and repetition. Stable environments can reproduce sampling and
scoring. Latency, network behavior, sampling and external model revisions
can change independently. Isolate runs from unrelated working tree edits.
The package includes benchmark code. Use the matching checkout for configs
and fixtures. No new mandatory Python dependencies.
