# Quorum Bench methodology v1

## Protocols

Every strategy sees the same task prompt. Case references never enter the
model discussion. The fixed protocol text lives in council/bench/strategies.py,
council/counselor.py, council/consensus.py and council/synthesis.py. The
manifest binds these files by source digest. Label names cheap and strong
denote configured roles, without an assumed quality ordering.

| Key | Protocol | Nominal logical calls |
|---|---|---|
| single_cheap | Select the first model's answer locally | 1 |
| single_strong | Select the second model's answer locally | 1 |
| self_consistency | Independent samples of the first model with strict majority | samples, default 3 |
| ensemble | Independent heterogeneous candidates followed by first-model synthesis | N + 1 |
| majority_vote | Parallel candidates, normalized strict majority, abstain on no majority | 3 for live panels, first model sampled twice |
| quorum_fixed | Sequential history-sharing panel and designated synthesis | rounds × N + 1 |
| quorum_consensus | Existing structured judge, bounded rounds and synthesis | up to rounds × (N + 1) + 1 |
| reflection | Initial response and one self-correction call | 2 |

N is two in the pilot. Scripted panels follow the fixture roster. Independent
calls never see sibling proposals. Majority requires more than half the
configured slots after whitespace folding and case folding. Select the first
matching raw answer. Missing slots count against a majority. Self-consistency
at zero temperature can produce identical responses. Record temperature,
pool composition, prompt differences and judge overlap as potential
confounders. A single-call run records one engine proposal round, no extra
model synthesis. Read actual call and dispatch counts after failures,
abstention, early stopping, retry or fallback.

## Workloads and controls

Use default for declared settings, fixed_cost for the same USD cap,
fixed_tokens for shared input, output and total limits, fixed_deadline for
the same time allowance, fixed_attempts for a dispatch ceiling and
fixed_models for common model eligibility. Every mode requires finite
attempt bounds. Additional limits apply simultaneously. The two-model
pool restricts eligibility in all modes. Equal ceilings can yield very
different actual costs. Do not compare disjoint samples or tune on the
held-out split. Predeclare the primary metric, effect of interest and budget.
Repeat under randomized strategy orders in separate experiments to check
order effects. A truncated experiment is diagnostic only.

The offline smoke test has seven scripted arithmetic scenarios sharing one
question. The responses include unanimous errors, correct minorities, an
invalid judge and failed participation. The ten provider and ten resource
replays inject failures and compare actual execution to expected invariants.
They never enter quality comparisons. A single-model resource fixture uses
ordinary synthesis and therefore dispatches twice. No real inference is
measured. Repeated scripts cannot establish independent model observations.

## Scoring and denominators

Exact compares literal text. Normalized folds case and whitespace. Numeric
accepts a whole signed number, grouped thousands, decimals or fractions and
uses rational equality or an inclusive absolute tolerance. Choice requires
one unambiguous ASCII letter with optional parentheses, period or Answer
prefix. JSON compares parsed canonical objects and rejects duplicate keys
and nonfinite values. Status, agreement and resource checks use execution
metadata. Parser errors remain distinct from incorrect parsed answers.
Empty responses receive no answer credit.

- N counts all selected case-repetition slots per quality strategy, including
  failed, cancelled, skipped, abstained and exhausted trials. Attempted excludes
  skipped rows. Completed includes partial completion. Overall accuracy is
  correct/N. Answered means nonempty text, including parse failures and
  degraded answers. Conditional accuracy is correct/answered. Coverage is
  answered/N. Failure, invalid, abstention, timeout, deadline and exhaustion
  rates each use N. Attempt timeout includes recovered timeouts. Flags can overlap.
- Candidate accuracy pools successful first-round proposals. Revision measures
  use the first usable initial candidate and an answered final result. Each
  transition divides by paired trials with that initial correctness. Minority
  opportunities require at least one correct initial answer and strictly
  fewer than half of usable initial answers correct. Preservation is final
  correctness on those opportunities. Fallback preservation conditions on a
  returned candidate and at least one initially correct proposal.
- Agreement category rates divide final assessments of each type by N.
  An agreed output requires stop_with_agreement and a nonempty final answer.
  False consensus is incorrect agreed outputs divided by agreed outputs,
  and separately divided by N. This measures the answer after synthesis.
  Verification remains independent. No probabilities are inferred.
- USD known is the sum of configured charges on reported usage plus explicit
  bills, with bills taking precedence. Estimates and uncertain reservations
  are separate. Accounting coverage is complete rows/N. Incomplete rows make
  mean, median and USD per correct answer unavailable. Otherwise divide spend
  by N or correct count respectively. No correct answers gives undefined cost
  per correct. Input, output, dispatch, call and round means divide by N.
  Utilization divides summed measured quantities by summed enabled caps.
  Cache hit rate uses logical calls. Zero denominators yield null.
- Latency uses monotonic time from panel preparation through collection.
  Exclude skipped and interrupted rows without timing. Median is the midpoint,
  p50/p95/p99 are nearest rank. Provider time sums attempt durations and
  can overlap. Overhead measures scoring and record preparation after collection.
  Throughput uses attempted trials per measured worker wall second including
  checkpoints. These are local timings. No first-token timing is claimed.

## Paired uncertainty and trade-offs

Compute second minus first accuracy after averaging repetitions within each
case. Resample whole paired case differences with replacement under the
recorded seed, then take the 2.5th and 97.5th percentiles. One case yields
no interval. Use strict majority correctness across repetitions for the binary
contingency table (first bit then second bit). Exact two-sided McNemar uses
the smaller discordant count and a binomial null of one half. No discordance
returns null. Report Bonferroni-adjusted values across strategy pairs.
Intervals are pointwise. Small samples, repeated prompts and post-hoc slices
are descriptive. Inferential claims require independent held-out cases and
adequate power. No claims follow from synthetic p-values.

Pareto dominance requires at least equal quality and no higher cost or
latency with one strict improvement. Report separate two-dimensional fronts
and coverage versus conditional accuracy. Missing objectives, skipped work
or cancellations exclude entries. Incomplete costs exclude cost fronts.
Review failures and abstention separately before drawing operational conclusions.

## Scientific decision gate for items 07–10

All questions below remain unanswered by the offline trial. Do not promote
a new default until a preregistered comparison on independent held-out tasks
shows acceptable paired quality, cost and tail latency across repetitions.

| Item | Evidence required |
|---|---|
| 07 Protocols | Compare independent ensembles, vote and sequential discussion. Measure harmful revisions, correct minorities, incremental rounds and marginal cost under the same caps |
| 08 Routing | Find categories where the stronger model repairs cheap errors. Test escalation on an untouched split against always-cheap and always-strong baselines |
| 09 Evidence | Audit wrong agreements and high-impact unsupported answers. Identify tasks requiring independent sources, executable checks or expert review |
| 10 Stopping | Measure agreement against correctness, fallback losses and risk versus coverage. Choose abstention using explicit loss for wrong, missing and late answers. Validate probability calibration only with real probabilities |

Report negative and inconclusive results. If accounting is incomplete,
withhold economic rankings until reconciled. Keep deployment private.
