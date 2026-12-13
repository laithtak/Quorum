# Provider resilience · roadmap 04

The public provider operation remains complete(messages). Counselor.respond
owns one logical model call. Dispatch runs inside middleware so a cache hit
can skip it. Every real transport attempt records a separate outcome.
Use the counselor path for retries and diagnostics. Calling an adapter's
complete method directly bypasses these policies.

```mermaid
flowchart TD
  Call[Logical model call] --> Cache{Cache hit?}
  Cache -->|Yes| Reuse[Return cached text and origin]
  Cache -->|No| Budget{Resources admitted?}
  Budget -->|No| Stop[Budget exhausted]
  Budget -->|Yes| Admit{Circuit admits?}
  Admit -->|No| Reject[Record local rejection]
  Admit -->|Yes| Try[Timed provider attempt]
  Try --> Ledger[Reconcile known usage]
  Ledger -->|Valid reply| Answer[Return proposal]
  Ledger -->|Cancelled| Cancel[Propagate cancellation]
  Ledger -->|Failure| Retry{Eligible and attempts remain?}
  Retry -->|No| Error[Raise sanitized error]
  Retry -->|Yes| Wait[Cancellable backoff]
  Wait --> Select[Primary or authorized final fallback]
  Select --> Budget
```

## Trusted SDK configuration

```python
from council import Counselor, Orchestrator, ProviderConfig, create_provider
from council.providers.contracts import BreakerPolicy, Rates, Recovery

def panel(model, backup_model, input_price, output_price):
    # Supply your own current rates in USD per million tokens.
    config = ProviderConfig(
        provider="ollama", model=model, connect_timeout=3, request_timeout=45,
        breaker=BreakerPolicy(threshold=3, recovery_seconds=30, probes=1),
        rates=Rates(input_usd=input_price, output_usd=output_price),
    )
    backup = create_provider(ProviderConfig(provider="ollama", model=backup_model))
    member = Counselor("reviewer", create_provider(config),
                       recovery=Recovery(max_attempts=3, attempt_timeout=30),
                       fallback=backup)
    return Orchestrator([member], rounds=1)
```

Fallback is optional. In the example the backup has unknown pricing.
A primary call can use at most two primary attempts and one final fallback.
Each synthesis or judge call has a separate allowance. Only a retryable
primary failure can trigger fallback. No fallback on refusal, authentication
failure, open circuit or caller cancellation. Both clients must use the
same adapter class, provider, explicit base URL, credential configuration
and extra options, and different model IDs. The developer must approve both
text models for the data and capabilities in question. Endpoint equality
does not certify a model's privacy policy. Do not mutate provider settings or
change implicit SDK environment defaults between constructions. There is no
automatic discovery, cross-provider failover or recursive fallback.

## Errors and recovery

ProviderError has TransientError and PermanentError subclasses. Inspect
error.failure or the frozen record. Only allowlisted SDK class names and
normalized metadata survive. Never serialize raw SDK exceptions, messages,
headers, credentials or endpoint URLs. Provider labels are allowlisted.
The model field is an opaque client-instance ID (BaseProvider.scope).
Use slot and fallback to resolve it against the trusted roster. Configuration
validation can fail before dispatch, with no transport charge.

| Failure | Default recovery eligibility |
|---|---|
| Connection, timeout, temporary unavailability, temporary rate limit | Eligible within configured bounds |
| Authentication, authorization, quota exhausted | Never |
| Invalid request, configuration, context overflow, unsupported capability | Never |
| Malformed response, refusal or filtering, unknown error | Never |
| Circuit open | Local rejection without transport |

Classification uses SDK status, known codes and error types. Unrecognized
vendor-specific details remain unknown. The default is one attempt. A
Recovery policy permits 1–8 attempts and can narrow the transient set. For
failure number n starting at one, use the lesser of max_delay and
initial_delay × multiplier^(n−1), then reduce it by a uniform fraction
between zero and jitter. A valid Retry-After delta or HTTP date is a floor.
If it exceeds the cap, stop. Waiting and the provider await are cancellable.

Connection and request timeouts default to 10 and 120 seconds respectively.
The per-attempt asyncio timeout defaults to the request timeout. An explicit
attempt_timeout overrides this outer timer. SDK transport limits still apply.
Timeout cleanup awaits cooperative cancellation, which may take longer than
the nominal limit. Remote work, duplicate charges and billing can continue.

OpenAI-compatible, OpenRouter, Ollama and Anthropic clients disable SDK
retries. Gemini requires HttpRetryOptions and configures a single attempt.
Legacy RetryMiddleware translates max_retries into max_attempts by adding
one. Multiple retry owners are rejected. Custom providers must disable hidden
retries. A consensus format correction is a separate logical call. There is
an optional [per-run ceiling](resource-management.md). With a budget the
shortest request, attempt and remaining run time wins. Local rejections
cannot trigger recovery or penalize a circuit. Ollama forwards max_tokens.

## Circuit ownership

Disabled by default. Each BaseProvider instance owns an independent breaker,
including separate fallback clients. Reuse a client for shared health on
one asyncio loop. Admission and settlement never yield. Count only selected
transient errors. A successful call resets the consecutive failure count.
An open circuit rejects before dispatch until its monotonic interval elapses.
In half-open state at most probes calls run concurrently. A counted failure
reopens the circuit. A successful last probe closes it. Cancellation releases
a probe without counting failure. An epoch prevents older in-flight results
from overwriting newer transitions. No cross-loop or distributed coordination.

## Failure and decision semantics

| Situation | Result |
|---|---|
| All logical calls succeed, including successful recovery | Completed, unless the assessment is unresolved |
| Failed proposals or ballots, usable final answer | Partially completed. Failed turns are display-only |
| Zero usable proposals | Failed with NoUsableProposals. Skip synthesis |
| Every proposal explicitly refused | Abstained, empty answer, no memory write |
| Until-consensus lacks enough participants | Abstained before synthesis when usable proposals remain |
| Judge failed, malformed or no agreement at cap | Keep the assessment and decision. A usable synthesis is partial |
| Fixed-round assessment lacks quorum | May synthesize a partial answer without claiming agreement |
| Designated synthesis exhausted or malformed | Failed, no replacement answer or memory write |
| Cancelled provider, recovery wait or stream | Cancelled, no late commit |

Approval of a structured verdict still does not verify truth. Earlier
assessments, minority views and stop decisions remain on run.result.
A repeated counselor object is rejected in voting rosters. Distinct slots
on similar models can still correlate. A failed ballot does not enter the
tally. Legacy placeholders never become prompts, ballot options or candidate
content. Fixed-round assessments and indeterminate decisions do not commit
when the stopping decision is insufficient or indeterminate.

## Reading charges

```python
async def inspect(panel, question):
    run = panel.prepare(question)
    try:
        return await run.collect()
    finally:
        if run.record:
            for attempt in run.record.attempts:
                print(attempt.phase, attempt.number, attempt.status,
                      attempt.tokens, attempt.pricing, attempt.cost_usd)
```

The ledger retains proposal, judge and synthesis attempts including failures,
fallbacks, timeouts, cancellations and local rejections. Failed calls can
supply TokenUsage via an exception's usage field. When absent, amounts stay
unknown. Reported and estimated token counts differ from missing tokens.
Explicit zero is preserved. Client-reported billed_usd takes precedence,
then explicit rates for a complete token split, then a supplied estimate.
Unrecognized pricing stays null. The old COST_TABLE and calculate_cost
utility are compatibility aids only. Unknown legacy lookups warn and return
the historical illustrative value. The live execution path never calls it.

The legacy numeric total is a subtotal of known amounts. Check cost_complete
before comparing runs. Even complete estimates are not invoices. Each cached
logical outcome references its source attempt UUID without another dispatch.
Only successful primary responses are cached. Keys partition sessions,
provider instances, endpoint and credential configuration, model, sampling
and messages. A fresh client cannot reuse old disk entries. Locally persisted
cache text is sensitive and requires private storage.

## Deployment and next gate

Keep the web service private. PR #5 added web configuration
restrictions and ownership checks. A session reuses its clients across
requests. Reconfiguration replaces them and resets breaker history.
Rebuilding SDK panels per request has the same effect. Do not accept fallback
destinations from untrusted input. No distributed authorization, rate limits
or outbound network policy are supplied here. Item 05 checks every attempt, retry,
fallback, judge repair and synthesis within the configured run limits. Current event retention is 512 entries
while the attempt ledger grows with dispatch count.
