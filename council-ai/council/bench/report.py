"""Full-denominator summaries and case-clustered, paired comparisons."""

from __future__ import annotations

import csv
import io
import json
import math
import random
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from statistics import mean, median

from .data import digest
from .prediction import Prediction
from .runner import atomic, dump


def ratio(a, b):
    return a / b if b else None


def percentile(values, p):
    if not values:
        return None
    seq = sorted(values)
    return seq[math.ceil(p * len(seq)) - 1]


def summarize(rows: list[Prediction]):
    n = len(rows)
    answers = sum(r.answered for r in rows)
    correct = sum(r.correct for r in rows)
    agreed = [r for r in rows if r.decision == "stop_with_agreement" and r.answered]
    wrong = sum(not r.correct for r in agreed)
    classified = [r for r in rows if r.initial and r.answered]
    minority = [r for r in rows if 0 < sum(r.initial) * 2 < len(r.initial)]
    fallback = [
        r for r in rows if (r.provenance or "").startswith("r") and r.reason and any(r.initial)
    ]
    attempts = [r for r in rows if r.status != "skipped"]
    timed = [r.latency_ms for r in attempts if r.status != "interrupted"]
    complete = sum(r.complete for r in rows)
    known = sum(r.known for r in rows)
    usable = n > 0 and complete == n
    metrics = {
        "selected": n,
        "attempted": len(attempts),
        "completed": sum(r.status in ("completed", "partially_completed") for r in rows),
        "answered": answers,
        "correct": correct,
        "incorrect": sum(r.answered and not r.invalid and not r.correct for r in rows),
        "accuracy": ratio(correct, n),
        "conditional_accuracy": ratio(correct, answers),
        "coverage": ratio(answers, n),
        "initial_accuracy": ratio(
            sum(sum(r.initial) for r in rows), sum(len(r.initial) for r in rows)
        ),
        "agreed": len(agreed),
        "false_consensus_given_agreement": ratio(wrong, len(agreed)),
        "false_consensus_overall": ratio(wrong, n),
        "minority_opportunities": len(minority),
        "minority_preserved": ratio(sum(r.correct for r in minority), len(minority)),
        "fallback_opportunities": len(fallback),
        "fallback_preserved": ratio(sum(r.correct for r in fallback), len(fallback)),
        "incomplete": n - complete,
        "accounting_coverage": ratio(complete, n),
        "known_usd": str(known),
        "billed_usd": str(sum(r.billed for r in rows)),
        "estimated_usd": str(sum(r.estimated for r in rows)),
        "uncertain_usd": str(sum(r.uncertain for r in rows)),
        "mean_usd": float(known / n) if usable else None,
        "median_usd": float(median([r.known for r in rows])) if usable else None,
        "usd_per_correct": float(known / correct) if usable and correct else None,
        "cache_hit_rate": ratio(sum(r.cache_hits for r in rows), sum(r.calls for r in rows)),
        "mean_ms": mean(timed) if timed else None,
        "median_ms": median(timed) if timed else None,
        "min_ms": min(timed, default=None),
        "max_ms": max(timed, default=None),
        "p50_ms": percentile(timed, 0.5),
        "p95_ms": percentile(timed, 0.95),
        "p99_ms": percentile(timed, 0.99),
    }
    for field in (
        "attempts",
        "calls",
        "input_tokens",
        "output_tokens",
        "rounds",
        "provider_ms",
        "overhead_ms",
    ):
        metrics["mean_" + field] = ratio(sum(getattr(r, field) for r in rows), n)
    for field, cap in [
        ("attempts", "max_provider_attempts"),
        ("known", "max_cost_usd"),
        ("input_tokens", "max_input_tokens"),
        ("output_tokens", "max_output_tokens"),
    ]:
        limits = [getattr(r.policy, cap) for r in rows]
        metrics[field + "_utilization"] = (
            float(sum(getattr(r, field) for r in rows) / sum(limits))
            if n and None not in limits and sum(limits) and (field != "known" or usable)
            else None
        )
    for label, flags in {
        "failed": [r.status == "failed" for r in rows],
        "abstained": [r.status == "abstained" for r in rows],
        "invalid": [r.invalid for r in rows],
        "skipped": [r.status == "skipped" for r in rows],
        "cancelled": [r.status in ("cancelled", "interrupted") for r in rows],
        "exhausted": [r.status == "budget_exhausted" for r in rows],
        "deadline": [r.reason in ("deadline", "experiment_deadline") for r in rows],
        "timeout": [
            r.reason in ("deadline", "experiment_deadline")
            or any(a["status"] == "timed_out" for a in r.attempts_detail)
            for r in rows
        ],
    }.items():
        metrics[label] = sum(flags)
        metrics[label + "_rate"] = ratio(sum(flags), n)
    for category in (
        "full_agreement",
        "partial_agreement",
        "significant_disagreement",
        "indeterminate",
        "insufficient_information",
    ):
        metrics[category + "_rate"] = ratio(sum(r.agreement == category for r in rows), n)
    for a, b in (("correct", True), ("incorrect", False)):
        group = [r for r in classified if r.initial[0] == b]
        for name, value in (("correct", True), ("incorrect", False)):
            metrics[a + "_to_" + name] = ratio(sum(r.correct == value for r in group), len(group))
    return metrics


def paired(left, right, seed, samples):
    def grouped(rows):
        result = defaultdict(dict)
        for r in rows:
            if r.repetition in result[r.case_id]:
                raise ValueError("Duplicate trial")
            result[r.case_id][r.repetition] = r.correct
        return result

    a, b = grouped(left), grouped(right)
    if not a or a.keys() != b.keys() or any(a[k].keys() != b[k].keys() for k in a):
        raise ValueError("Unpaired workload")
    diff = [mean(b[k].values()) - mean(a[k].values()) for k in sorted(a)]
    rng = random.Random(seed)
    draws = (
        [sum(rng.choices(diff, k=len(diff))) / len(diff) for _ in range(samples)]
        if len(a) > 1
        else []
    )
    table = {"00": 0, "01": 0, "10": 0, "11": 0}
    for k in a:
        table[str(int(mean(a[k].values()) > 0.5)) + str(int(mean(b[k].values()) > 0.5))] += 1
    count = table["01"] + table["10"]
    tail = min(table["01"], table["10"])
    term = 1
    total = 1
    for i in range(1, tail + 1):
        term = term * (count - i + 1) // i
        total += term
    return {
        "cases": len(a),
        "delta": mean(diff),
        "ci95": [percentile(draws, 0.025), percentile(draws, 0.975)],
        "table": table,
        "mcnemar_exact": min(1.0, 2 * total / 2**count) if count else None,
        "descriptive": len(a) < 30,
    }


def frontier(groups, objectives=("accuracy", "mean_usd", "mean_ms")):
    eligible = {
        k: tuple(
            m[v] if v in ("accuracy", "coverage", "conditional_accuracy") else -m[v]
            for v in objectives
        )
        for k, m in groups.items()
        if not m["skipped"] and not m["cancelled"] and all(m[v] is not None for v in objectives)
    }
    return sorted(
        k
        for k, x in eligible.items()
        if not any(y != x and all(a >= b for a, b in zip(y, x)) for y in eligible.values())
    )


def load(out):
    info = json.loads((out / "manifest.json").read_text())
    header = {
        k: v
        for k, v in info.items()
        if k
        not in ("experiment", "prediction_digest", "started", "updated", "wall_seconds", "complete")
    }
    if digest(header) != info["experiment"]:
        raise ValueError("Manifest checksum mismatch")
    rows = [
        Prediction.model_validate_json(s)
        for s in (out / "predictions.jsonl").read_text().splitlines()
    ]
    if (
        not info["complete"]
        or len(rows) != info["limits"]["trials"]
        or len({r.key for r in rows}) != len(rows)
        or any(r.experiment != info["experiment"] for r in rows)
    ):
        raise ValueError("Incomplete or incompatible predictions")
    if digest([r.model_dump(mode="json") for r in rows]) != info.get("prediction_digest"):
        raise ValueError("Prediction checksum mismatch")
    return info, rows


def report(out: Path):
    info, rows = load(out)
    cfg = info["config"]
    groups = defaultdict(list)
    checks = []
    for r in rows:
        engineering = r.evaluator in ("status", "resources", "agreement")
        if (
            engineering
            or r.invariant is not None
            or (r.dataset == "consensus" and r.strategy == "quorum_consensus")
        ):
            checks.append(bool(r.invariant))
        if not engineering:
            groups[r.strategy].append(r)
    metrics = {k: summarize(v) for k, v in groups.items()}
    pairs = {
        a + " vs " + b: paired(groups[a], groups[b], cfg["seed"], cfg["bootstrap"])
        for a, b in combinations(groups, 2)
    }
    for pair in pairs.values():
        p = pair["mcnemar_exact"]
        pair["bonferroni"] = None if p is None else min(1, p * len(pairs))
    slices = {}
    for key, group in groups.items():
        for field in ("category", "difficulty"):
            for value in sorted({getattr(r, field) for r in group if getattr(r, field)}):
                slices[f"{key}/{field}/{value}"] = summarize(
                    [r for r in group if getattr(r, field) == value]
                )
    results = {
        "strategies": metrics,
        "slices": slices,
        "paired": pairs,
        "invariants": {"passed": sum(checks), "total": len(checks)},
        "throughput": ratio(sum(r.status != "skipped" for r in rows), info["wall_seconds"]),
        "execution_totals": {
            "dispatches": sum(r.attempts for r in rows),
            "logical_calls": sum(r.calls for r in rows),
            "incomplete": sum(not r.complete for r in rows),
            "overruns": sum(r.overrun for r in rows),
            "compactions": sum(r.compacted for r in rows),
        },
        "pareto": frontier(metrics),
        "quality_cost": frontier(metrics, ("accuracy", "mean_usd")),
        "quality_latency": frontier(metrics, ("accuracy", "mean_ms")),
        "coverage_quality": frontier(metrics, ("coverage", "conditional_accuracy")),
    }
    dump(out / "metrics.json", results)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["strategy", *summarize([])])
    writer.writeheader()
    for key, m in metrics.items():
        writer.writerow({"strategy": key, **m})
    atomic(out / "comparison.csv", buf.getvalue())
    lines = [
        f"# {cfg['name']} · {info['label']}",
        "",
        f"Datasets — {', '.join(sorted({r.dataset for r in rows}))}. {len(info['cases'])} inputs, {len(rows)} trials. {sum(checks)}/{len(checks)} replay checks passed.",
        "",
        "Synthetic scores and timings describe scripted behavior only."
        if not cfg["live"]
        else "Live observations depend on model revisions and network conditions.",
        "",
        "|Strategy|N|Accuracy|Coverage|Failures|Exhausted|Agreement stops with answer|Wrong among agreed|Known USD|Incomplete|p95 ms|",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for key, m in metrics.items():
        lines.append(
            "|"
            + key
            + "|"
            + "|".join(
                str(round(m[k], 5))
                if isinstance(m[k], float)
                else str(m[k])
                if m[k] is not None
                else "—"
                for k in (
                    "selected",
                    "accuracy",
                    "coverage",
                    "failed",
                    "exhausted",
                    "agreed",
                    "false_consensus_given_agreement",
                    "known_usd",
                    "incomplete",
                    "p95_ms",
                )
            )
            + "|"
        )
    lines.extend(
        [
            "",
            "Known USD is a subtotal. Cost comparisons exclude incomplete accounting. Failures and skipped trials stay in overall accuracy.",
            "",
            "## Paired differences",
            "",
            "Second minus first, paired case bootstrap 95% intervals. Small samples are descriptive. See metrics.json for contingency tables and adjusted tests.",
            "",
        ]
    )
    for key, m in pairs.items():
        lines.append(f"- {key} — {m['delta']:.4f}, interval {m['ci95']}")
    lines.extend(
        [
            "",
            "Comparable cost frontier — " + (", ".join(results["pareto"]) or "unavailable"),
            "",
            "Inspect predictions.jsonl for individual failures and metrics.json for slices. Agreement alone provides no verification.",
        ]
    )
    atomic(out / "report.md", "\n".join(lines) + "\n")
    return results
