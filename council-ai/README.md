# Quorum Python package

This directory contains Quorum’s Python source and the `council` CLI. Install it [from this repository](../README.md#install-from-source), not from the unrelated `council-ai` project on PyPI.

**Full documentation:** see the [root README](../README.md).

See [execution records and cancellation](../docs/architecture/execution.md)
for run-scoped usage, safe diagnostics and concurrent session behavior.

[Consensus configuration and examples](../docs/architecture/consensus.md)
describe structured judges, quorum rules and how to inspect dissent.

[Provider recovery and attempt accounting](../docs/architecture/provider-resilience.md)
covers retry policy, optional fallback, per-client circuit breakers, failure
records and USD subtotals. Check result.execution.cost_complete before
interpreting a numeric total.
