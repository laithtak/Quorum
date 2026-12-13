# ADR 002 · Separate agreement from evidence

Proposed. A shared error can produce unanimous answers. Replacing the current
regular expression with exact YES matching still loses minority positions.

Validate verdicts against a versioned schema with an agreement category,
candidate references and unresolved disagreements. Reject missing or unknown
references. Malformed output cannot authorize early success. Keep provider
errors outside the candidate set. Independently check final claims against
identified sources or deterministic rules. Preserve unverified status when
no check ran.

This adds schema handling and possible verification cost. Test unanimous
wrong answers, contradictory sources and missing evidence. Measure false
consensus separately from accuracy before adopting adaptive stopping.

## Item 03 decision

Adopt the [v1 contract](../architecture/consensus.md). Combine a qualitative
judge with independent exact-answer counts over the configured roster.
Prefer conservative false negatives over accepting an ungrounded judge
majority. Retain structured dissent even when the selected text omits it.
Defer reliability weights to Bench evidence and verification to item 09.
