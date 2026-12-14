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

## Resource limits

Pass a Budget to Orchestrator or load a trusted local configuration.
The [reference and example](../docs/architecture/resource-management.md)
cover all limits, versioned provider rates and context behavior.

```python
from council import Budget, Orchestrator

async def evaluate(members, question):
    policy = Budget(max_provider_attempts=8, synthesis_attempts=1,
                    max_concurrent_calls=2, deadline_ms=15000)
    run = Orchestrator(members, rounds=1, budget=policy).prepare(question)
    result = await run.collect()
    return result.final_response, run.record.state, run.record.budget
```

Exhaustion defaults to an empty answer. Inspect the record even if text is
present. An opt-in best_available answer carries the original candidate ID.

## Quorum Bench SDK

From the source checkout root, use the [CLI guide](../benchmarks/README.md)
or the async API with a fresh output directory.

```python
from pathlib import Path
from council.bench.data import Experiment
from council.bench.runner import execute
from council.bench.report import report

async def smoke():
    root = Path("benchmarks")
    cfg = Experiment.model_validate_json((root / "configs/offline.json").read_text())
    out = root / "results/sdk-demo"
    await execute(cfg, root / "fixtures", out)
    return report(out)
```

See the [architecture](../docs/architecture/benchmarking.md) and
[comparison ADR](../docs/adr/004-fair-comparison.md).
