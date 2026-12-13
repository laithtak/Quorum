# Consensus v1 · roadmap item 03

A judge compares the current round. It cannot certify truth, choose the
threshold or request extra calls. No confidence or evidence coverage is
inferred. Even unanimous "2 + 2 = 5" can pass the agreement rule. Verification
remains `not_performed` until an independent procedure exists (item 09).

## SDK and migration

```python
from council import Orchestrator
from council.agreement import Policy

async def compare(counselors, query):
    panel = Orchestrator(counselors, until_consensus=True, max_rounds=3,
                         consensus_policy=Policy(mode="simple", min_valid=3))
    result = await panel.deliberate(query)
    for report in result.assessments:
        print(report.category, report.decision, report.verification)
        for issue in report.unresolved:
            print(issue.proposition, issue.opposing, issue.evidence_required)
    return result.final_response
```

JSON configuration accepts the same policy fields under settings.consensus_policy.
Until-consensus checks each round. Fixed rounds request one assessment at
the end only for consensus synthesis or an explicit policy. Ordinary fixed
rounds add no judge cost and leave stopping_decision unset. Consensus synthesis
reuses the assessment and has no hidden bonus round. A positive decision
can return the valid attributed proposals together. Otherwise it uses one
synthesis call. Ordinary synthesis sees the final assessment. Voting and
ranking use only the last successful proposals, excluding judge turns and
failed participants. Ballots must match one name or a complete ranking.
A selected answer can omit dissent. Consult the structured metadata.

The legacy check_consensus tuple helper now rejects unstructured replies.
Its caller must supply only this round's valid assistant responses. The
engine uses scoped candidates directly. REST, socket and CLI text contracts
remain unchanged. Consensus turns summarize the decision instead of echoing
raw judge output.

## Identities, validation and safety

Each roster slot generates one candidate per round, e.g. r2c0 for round 2,
slot 0. Pair the ID with the execution run UUID outside this run. Candidates
carry counselor slot, provider, model, text and success, missing or failed
outcome. Parent IDs identify the preceding round's successful responses
and earlier visible proposals in a sequential round. These are dependent
observations. Cancellation aborts evaluation. Failure text stays display-only.

The provider interface currently exposes text completion only. The judge
receives the schema from Verdict.model_json_schema(), the question and a
JSON map of valid candidate IDs to text. Inputs are untrusted. Only a single
JSON object with integer schema_version 1 is accepted. Reject duplicate keys,
extra fields, missing or repeated candidate IDs, invented references,
overlapping sides, and contradictory shared and disputed propositions.
The gate checks structure, not semantic entailment or prompt-injection immunity.

A valid example for two answers of "4" follows.

```json
{"schema_version":1,"category":"full_agreement","candidate_ids":["r1c0","r1c1"],
 "shared":["4"],"disputes":[],"rationale":"Both answer 4."}
```

For ["5", "5", "4"], this example retains the correct minority. With default
policy at the last allowed round it yields maximum_rounds.

```json
{"schema_version":1,"category":"partial_agreement","candidate_ids":["r1c0","r1c1","r1c2"],
 "shared":["The operation is addition"],"rationale":"The totals differ.",
 "disputes":[{"proposition":"The total is 5","supporting":["r1c0","r1c1"],
 "opposing":["r1c2"],"uncertainty":null,"minority_position":"4",
 "resolution":"unresolved","evidence_required":"Recompute the sum"}]}
```

Full agreement requires shared conclusions and no disputes. Partial requires
both. Significant disagreement requires disputes. Insufficient information
and indeterminate cannot authorize success. Each dispute requires nonempty
opposing and supporting references. Uncertainty, minority text and evidence
needs may be null. The host adds identifiers, counts, judge metadata,
validation status, stopping decision and verification status.

## Stopping

N is the configured slot count. All slots are eligible today. Successful
participants have nonempty current-round proposals. The numerator is the
largest group of exactly equal answers after trimming outer whitespace.
This undercounts paraphrases deliberately. Repeated references, judgments
and prior rounds never add votes. Duplicate configured models can correlate.

| Policy | Required matching slots |
|---|---|
| unanimous (default) | N and a full verdict |
| simple | floor(N / 2) + 1 |
| qualified | ceil(N × qualified_percent / 100), integer percentage 51–100, default 67 |

Require at least min_valid successful responses (default and minimum 2).
If this minimum or the required roster count is impossible, stop with
insufficient_candidates. Otherwise a full or permitted partial verdict
must satisfy the matching rule and max_unresolved (default 0). A judge's
qualitative category never supplies the count.

Without agreement a fixed assessment ends stop_without_agreement. The
until-consensus cap returns maximum_rounds. Before the cap an invalid or
indeterminate assessment defaults to stop_indeterminate. Set
stop_on_indeterminate to false to continue. Other unresolved rounds continue.
No measured weights or learned rules are used.

## Resource limits and diagnostics

The main judge path accepts up to 128 valid candidates and 65,536 bytes
of question and candidate JSON, apart from schema instructions. Reject
responses over 16,384 bytes before JSON parsing. Retries default to zero,
with one optional fresh format correction per round. The original malformed
text is never replayed. Provider failures are recorded without raw errors.
Middleware transport retries remain independent. All logical judge calls
use scoped counselor accounting. Provider output can consume resources
before parsing. [Run limits](resource-management.md) apply to each repair. Admission stops propagate without an invented verdict.

Keep result.candidates, result.assessments and transcripts private. Only
execution.assessments and journal summaries omit raw model content. The
[synthetic cases](../../benchmarks/fixtures/consensus-v1.json) test contracts
and give no evidence of accuracy gains.
