# Execution contract v1

Orchestrator.prepare creates a single-use Run. The run owns its ledger, safe
configuration, scoped counselor copies and one async generator. Both legacy
entry points delegate to this pipeline. Keep the handle for failures.

```python
from contextlib import aclosing

async def inspect_run(orchestrator, query):
    run = orchestrator.prepare(query)
    async with aclosing(run.stream()) as stream:
        async for item in stream:
            print(item)  # completed turn or final string
    return run.record.model_dump_json()
```

For a collected result use `await run.collect()` or the existing
`await orchestrator.deliberate(query)`. The latter returns a DeliberationResult
with an additional optional execution field. The mutable transcript and legacy
usage list are separate from the frozen Record. Only serialize that record
for diagnostics. The run, result, provider objects and original exceptions
can contain private data. Use a UUID for optional request_id correlation.

## Transitions

| Current | Allowed successors |
|---|---|
| PENDING | EXECUTING, FAILED, CANCELLED |
| EXECUTING | DELIBERATING, FAILED, CANCELLED |
| DELIBERATING | DELIBERATING, SYNTHESIZING, ABSTAINED, FAILED, CANCELLED |
| SYNTHESIZING | COMPLETED, PARTIALLY_COMPLETED, FAILED, CANCELLED |
| Any terminal | None |

With [resource policies](resource-management.md), EXECUTING, DELIBERATING and
SYNTHESIZING can also end in BUDGET_EXHAUSTED. Its sole terminal event is
budget.exhausted. Inspect record.budget for the reason, candidate ID, held
charges and remaining resources. ROUTING and VERIFYING are reserved and
unreachable. One failed proposal can still yield a partial answer. Failed proposals stay outside model prompts.
Judge errors produce an assessment. Synthesis failures propagate. A failed run has no session commit.

## Ordering and payloads

Every event has schema_version 1, event_id and run_id UUIDs, a UTC timestamp,
state, type, sequence starting at 1 and nullable payload. The coordinator
serializes journal writes synchronously on the owning event loop. Concurrent
model completions appear in observed order. Transcript order follows the
roster. A record retains the last 512 events and all per-call outcomes.
Use the first sequence to detect truncation. Outcomes scale with logical
calls. Configure max_model_calls and max_provider_attempts to bound retention.

| Type | Meaning |
|---|---|
| run.started | Handle prepared in pending state |
| run.state.changed | Entry to an active stage, including repeated deliberation |
| deliberation.round.started / completed | One-based number, including judge work |
| model.started | Zero-based roster slot and call ID equal to the start sequence |
| model.completed / failed / cancelled | Same slot and call with outcome and optional usage |
| synthesis.started / completed | Engine invocation and successful return |
| run.completed / failed / cancelled / abstained | Sole terminal event, with partial success distinguished by state |

The slash shorthand repeats the prefix. Round, model, assessment and provider events carry payloads. Events omit message text, provider configuration, names and raw
exceptions. Calls include judging and synthesis. Reported zero is distinct
from unknown usage. Cache hits have status cached and add no spend. Legacy
totals are estimates for reported usage only. Middleware retries count as
one logical call. Monotonic starts are local to the process.

## Ownership and cancellation

Each run snapshots settings at preparation and memory at first consumption.
Session memory uses optimistic concurrency on one event loop. The first
successful revision check commits synchronously after middleware and before
the final string. Partial answers can commit except for insufficient or indeterminate stopping decisions. Changing or clearing history
invalidates older snapshots. A stale write raises StaleHistory, maps to HTTP
409 or a socket error and close, and requires a fresh request. Provider
work and middleware effects cannot be rolled back. Memory and cache scopes
are process-local logical boundaries, with no distributed or tenant guarantees.
Shared providers and custom middleware must support concurrent invocation.

Use run.cancel_pending() before dispatch or run.schedule() and task.cancel()
for collection, then await the task. Scheduling through this helper handles
cancellation before the coroutine starts. During streaming use aclosing as
above, especially when breaking early. Closing after the final answer cannot
undo completion. A bare break need not close a generator promptly. Parallel
children are cancelled and drained on exit. Remote billing can continue.
Socket disconnects are detected at I/O boundaries. No provider token stream,
background worker or remote cancellation protocol is implied.

## Local checks

From council-ai install `python -m pip install -e ".[dev,web]" coverage build`.
Install socksio when HTTPX uses a SOCKS proxy. Run
`python -m coverage run --source=council -m pytest -q`,
`python -m coverage report`, `ruff check council tests` and `python -m build`.
Web smoke tests need the web extra. CI installs it. SDK tests use mock
providers and do not require paid credentials.

## Consensus extension

During deliberation, consensus.started and consensus.invalid carry round
numbers. consensus.assessed, optional consensus.disagreement_detected and
consensus.stopping_decision carry the same immutable, content-free summary.
The terminal record also retains those summaries across event eviction.
Judge calls and retries use ordinary model events. Cancellation may leave
a started assessment without a decision. The run terminal event is still
unique. See [policy and schema](consensus.md).

## Attempt records

See [provider resilience](provider-resilience.md). provider.attempt.started
is followed by a completed, failed, timed_out, rejected or cancelled outcome
and usage.reconciled. Retry scheduling, fallback starts and circuit changes
use provider.retry.scheduled, provider.fallback.started and
provider.circuit.opened, half_open or closed. Link by run_id, call and
attempt_id. Attempt numbers reset for each call. Completion order may differ
from admission order. Cache hits have no new attempt.

REST responses add execution_status, stopping_decision and cost_complete.
The socket adds degraded status and incomplete cost indicators as needed.
An exhausted provider failure returns a generic HTTP 502 or socket error.
CLI and SDK clients should inspect the terminal state before using the answer.
