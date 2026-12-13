# Run resources · item 05

Pass a frozen Budget to Orchestrator or put a budget object beside settings
in a trusted JSON or YAML file. A provider context_window also enables the
ledger. Otherwise execution.budget stays null. The web allowlist rejects
client budgets, pricing and context overrides. Keep the service private.

## SDK and configuration reference

```python
from council import Budget, Counselor, Orchestrator, ProviderConfig, create_provider
from council.providers.contracts import Rates

def bounded_panel(model, input_rate, output_rate, window):
    cfg = ProviderConfig("ollama", model, max_tokens=512, context_window=window,
                         rates=Rates(input_usd=input_rate, output_usd=output_rate, version=1))
    return Orchestrator(
        [Counselor("reviewer", create_provider(cfg))], rounds=1,
        budget=Budget(max_cost_usd="0.05", max_total_tokens=36000,
                      max_provider_attempts=3, synthesis_attempts=1,
                      deadline_ms=15000, overflow="truncate_history",
                      exhaustion="best_available"),
    )
```

For example, add this top-level field to an existing local configuration.
Set each counselor's max_tokens and context_window to match the endpoint.
For a dollar cap also supply each counselor's rates object with input_usd,
output_usd and a positive integer version. Prices are USD per million tokens.

```yaml
budget:
  max_input_tokens: 30000
  max_output_tokens: 6000
  max_total_tokens: 36000
  max_model_calls: 8
  max_provider_attempts: 12
  max_rounds: 3
  deadline_ms: 15000
  max_concurrent_calls: 3
  queue_timeout_ms: 2000
  synthesis_attempts: 1
  overflow: truncate_history
  exhaustion: stop
```

| Field | Admission rule |
|---|---|
| max_cost_usd | Decimal USD through 12 fractional places, up to 1 billion. Unknown rates reject before transport |
| max_input_tokens, max_output_tokens, max_total_tokens | Separate cumulative counts and their sum. Reserve full requested max_tokens each time. Reduce that setting explicitly to fit smaller requests |
| max_model_calls | Counts counselor invocations including cache hits, ballots, judge repairs and synthesis |
| max_provider_attempts | Counts dispatched attempts, including failed retries and approved fallback. Undispatched circuit rejections release the slot |
| max_rounds | Additional ceiling on started rounds. Existing fixed or consensus settings still select the intended stopping point |
| synthesis_attempts, synthesis_cost_usd | Portions of corresponding limits protected from proposals and judges. Default zero. All synthesis calls including ballots share them |
| context_window | Per-request window. The smaller configured run or provider window wins |
| overflow | reject by default, truncate_history or compact |
| deadline_ms | Elapsed monotonic time starting at prepare, including scheduling delay |
| max_concurrent_calls, queue_timeout_ms | 1–1024 concurrent provider admissions and an optional semaphore wait cap in ms. Zero wait allows immediate acquisition only |
| exhaustion | stop by default, or best_available for explicit unsynthesized fallback |

Omitted ceilings are disabled. Zero is binding. Integer counters and times
are bounded by 10^12. A holdback requires a matching cap. Reserve enough
for every intended synthesis call including its input and potential retries.
Holdbacks prevent spending that allowance early. They cannot ensure that
context, token limits, time or the remaining call count permit synthesis.
On any rejection the run stops admitting new calls, even if a cheaper
alternative might exist. No implicit rerouting or extra summarization.

## Admission and accounting

```mermaid
sequenceDiagram
  participant C as Counselor
  participant D as Dispatch
  participant L as Run ledger
  participant P as Provider
  C->>L: Count logical call
  C->>D: Cache miss
  loop Each eligible attempt
    D->>L: Acquire permit and reserve all dimensions
    alt Circuit closed or probe available
      D->>L: Recheck deadline and mark dispatched
      D->>P: Await capped completion
      P-->>D: Response, failure or cancellation
      D->>L: Settle usage or retain uncertainty
    else Circuit rejects
      D->>L: Release reservation
    end
    D->>L: Return permit before any backoff
  end
```

One asyncio loop owns the ledger. Validation and mutation never suspend.
Each unique attempt receives a run-bound reservation object. Only the original
object can transition from reserved to released or dispatched. Only dispatched
attempts can reconcile once. Available capacity subtracts consumed, uncertain
and active amounts, floored at zero. Parallel contenders may lose admission
even when a later settlement would have freed enough. Already admitted work
can finish. No lock is held across I/O. The optional concurrency limit bounds
proposal workers to twice the permit count. Remaining roster entries wait
in the iterator. Queue timeout starts at the semaphore. The deadline covers
both waits. No global or provider-wide semaphore is implied. Existing rate
middleware runs outside transport admission.

Inspect result.execution.budget together with attempts and cost_complete.

- consumed contains reported complete token splits, dispatch count and the
  known dollar subtotal. billed_usd is the subset supplied as an explicit
  bill. Otherwise apply the reservation's frozen rates to reported tokens.
  Decimal charges round upward to trillionths of a dollar. Legacy float
  totals remain for compatibility.
- estimated_usd tracks estimates outside the known subtotal. Missing rates
  without a monetary ceiling permit dispatch. A zero subtotal in an incomplete
  record says nothing about the missing charges. Explicit reported zero counts.
- uncertain holds the full unresolved reservation for each missing dimension.
  Estimated, absent or inconsistent token splits cannot free token capacity.
  A reported bill can resolve cost independently. unresolved counts attempts
  missing either dimension. Unknown unpriced spend has no numeric bound.
  cost_complete describes monetary reconciliation only.
- active is outstanding at snapshot time. released sums unused quantities
  returned across attempts and can exceed the initial cap through reuse.
  available rounds subtract started rounds. rounds_completed counts rounds
  that also finished any required assessment. rejected counts local budget
  stops. Circuit refusals appear separately in attempt records.
- An overrun records actual excess and blocks new work if a run limit was
  exceeded. Previously dispatched work and external charges cannot be undone.
  The 512-event journal exposes reservation and attempt IDs, balances,
  remaining time, pricing status, rate version and compaction counts without
  prompts. Per-call records and attempt IDs scale with admitted work. Set
  finite call, attempt, round and time limits for bounded retention.

## Estimation and context

BaseProvider.estimate_input receives the final messages after persona,
history, proposals, judge data, instructions and synthesis are assembled.
The default estimates UTF-8 bytes plus 16 per message and 32 per request.
Override locally for model-specific framing or tool schemas. No remote
counting calls occur. The full requested output cap is reserved. Built-in
adapters pass max_tokens or max_output_tokens. Verify endpoint support and
disable hidden retries in custom providers. Pricing is scoped to the
configured client and model. Supply conservative rates covering all billed
tokens, including cache writes or reasoning where applicable. No assumed
cache discounts, model-name table, fixed fees or non-token tariffs are
included. Leave rates unset for unsupported tariffs to prevent admission
under a strict cap. Token estimates, server templates, late charges and
provider-side enforcement can differ. These are local admission guarantees
under the supplied bounds, never an invoice guarantee.

When estimated input plus output exceeds the window, truncate_history
drops complete oldest session pairs first, preserving system summaries.
compact may then remove earlier byte-identical assistant repeats while
retaining the last copy. Unique current deliberation, unresolved assessments,
instructions and current user data remain intact. Reject if still oversized.
Only the outgoing copy changes. No generated summary. Cached content bypasses
provider admission and counts in later prompts when reused.

## Deadline and terminal outcomes

The shorter provider request and recovery timeouts apply within remaining
run time. Backoff that cannot fit terminates immediately with deadline.
Cancellation drains local stage tasks, returns permits and releases probes.
Dispatched calls without usage remain uncertain. A caller cancellation
propagates as cancelled. A local deadline or budget rejection never penalizes
the circuit. Retryable transport timeouts still participate in breaker health.
Checks resume after each stream yield. Synchronous code, consumer pauses,
uncooperative cancellation and remote computation can extend wall time.
Close abandoned streams explicitly.

A rejection produces one budget.exhausted terminal event and state
budget_exhausted. Inspect budget.reason for the failed dimension, context,
unknown_price, deadline or concurrency. No memory commit occurs. With
best_available the latest successful round's first usable roster slot is
returned unchanged and budget.candidate_id identifies it. This deterministic
selection makes no quality or verification claim. Without a usable candidate,
or with stop, the final string is empty. Earlier assessments and dissent remain
available. A blocked judge cannot establish consensus. A synthesis transport
failure still fails the run and retains charges. Ordinary refusal, insufficient
participation, partial outcomes and successful runs retain the existing
[provider contract](provider-resilience.md).

See [ADR 003](../adr/003-resource-admission.md) and the
[ten offline cases](../../benchmarks/fixtures/resources-v1.json). Tests use
10 synthetic input and 20 output tokens at one dollar per million each.
They measure accounting behavior only. The single-model case includes a
synthesis call. Item 06 will compare strategies with a reproducible manifest.
