"""Evaluator-only code, run after inference. Raw text is opt-in."""

from __future__ import annotations

import json
import time
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from ..execution import utcnow
from ..providers.contracts import Contract
from ..resources import Budget
from .data import Case, Item, digest, normalize


class Prediction(Contract):
    experiment: str
    key: str
    case_id: str
    dataset: str
    revision: str
    category: str
    difficulty: str | None
    strategy: str
    repetition: int
    input_hash: str
    policy: Budget
    timestamp: str
    status: Literal[
        "pending",
        "completed",
        "partially_completed",
        "abstained",
        "failed",
        "budget_exhausted",
        "cancelled",
        "interrupted",
        "skipped",
    ] = "pending"
    evaluator: str = "exact"
    models: tuple[str, ...] = ()
    overrun: bool = False
    compacted: int = 0
    candidate_ids: tuple[str, ...] = ()
    reason: str | None = None
    error: str | None = None
    run_id: str | None = None
    agreement: str | None = None
    decision: str | None = None
    verification: Literal["not_performed"] = "not_performed"
    provenance: str | None = None
    answer: str | None = None
    normalized: str | None = None
    candidates: tuple[str, ...] = ()
    initial: tuple[bool, ...] = ()
    answered: bool = False
    invalid: bool = False
    correct: bool = False
    invariant: bool | None = None
    attempts: int = 0
    calls: int = 0
    rounds: int = 0
    cache_hits: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    known: Decimal = Decimal(0)
    estimated: Decimal = Decimal(0)
    uncertain: Decimal = Decimal(0)
    billed: Decimal = Decimal(0)
    complete: bool = True
    unresolved: int = 0
    latency_ms: float = 0
    provider_ms: float = 0
    overhead_ms: float = 0
    attempts_detail: tuple[dict, ...] = ()


def evaluate(case: Case, text: str, observed: dict) -> tuple[bool, bool, str | None]:
    if case.method == "resources":
        target = json.loads(case.reference)
        return all(k in observed and observed[k] == v for k, v in target.items()), False, None
    if case.method in ("status", "agreement"):
        actual = observed.get(case.method)
        return actual == case.reference, False, actual
    if not text.strip():
        return False, False, None
    try:
        value = normalize(text, case.method)
        expected = normalize(case.reference, case.method)
        if case.method == "tolerance":
            return (
                abs(Fraction(value) - Fraction(expected)) <= Fraction(str(case.tolerance)),
                False,
                value,
            )
        return value == expected, False, value
    except (ValueError, RecursionError, OverflowError):
        return False, True, None


def blank(experiment: str, item: Item, key: str, rep: int, policy: Budget) -> Prediction:
    c = item.case
    return Prediction(
        experiment=experiment,
        key=digest([experiment, c.id, key, rep]),
        case_id=c.id,
        evaluator=c.method,
        dataset=c.dataset,
        revision=c.revision,
        category=c.category,
        difficulty=c.difficulty,
        strategy=key,
        repetition=rep,
        policy=policy,
        input_hash=digest(c.prompt),
        timestamp=utcnow().isoformat(),
    )


def measure(
    base: Prediction, case: Case, run, start: float, raw: bool, error: str | None = None
) -> Prediction:
    elapsed = (time.monotonic() - start) * 1000
    rec = run.record
    b = rec.budget
    result = run.result
    text = result.final_response
    assessment = result.assessments[-1] if result.assessments else None
    agreement = assessment.category.value if assessment else None
    decision = assessment.decision.value if assessment else None
    status = rec.state.value
    reason = b.reason
    if not text and status in ("completed", "partially_completed"):
        status, reason = "abstained", "no_majority"
    if status == "abstained" and not reason:
        reason = decision or "refusal"
    observed = {
        "status": status,
        "agreement": agreement,
        "attempts": [a.status for a in rec.attempts],
        "tokens": [a.total_tokens for a in rec.attempts],
        "dispatches": b.consumed.provider_attempts,
        "input_tokens": b.consumed.input_tokens,
        "output_tokens": b.consumed.output_tokens,
        "cost_usd": f"{b.consumed.cost_usd:.6f}",
        "uncertain_usd": f"{b.uncertain.cost_usd:.6f}",
        "reason": reason,
        "complete": b.cost_complete,
    }
    correct, invalid, value = evaluate(case, text, observed)
    engineering = case.method in ("resources", "agreement", "status")
    initial = [c.content for c in result.candidates if c.round == 1 and c.outcome == "success"]
    flags = tuple(evaluate(case, x, {})[0] for x in initial) if not engineering else ()
    provenance = b.candidate_id
    if text and not provenance:
        if base.strategy.startswith("single") or base.strategy in (
            "self_consistency",
            "majority_vote",
        ):
            provenance = next((c.id for c in result.candidates if c.content == text), None)
        else:
            provenance = "revision" if base.strategy == "reflection" else "synthesis"
    invariant = (
        correct
        if engineering
        else (
            decision == case.metadata["stop"]
            if base.strategy == "quorum_consensus"
            and case.dataset == "consensus"
            and "stop" in case.metadata
            else None
        )
    )
    details = tuple(
        {
            "id": str(a.attempt_id),
            "slot": a.slot,
            "call": a.call,
            "model": (
                run.counselors[a.slot].fallback if a.fallback else run.counselors[a.slot].provider
            ).model_name,
            "elapsed_ms": a.elapsed_seconds * 1000,
            "input_tokens": a.prompt_tokens,
            "output_tokens": a.completion_tokens,
            "pricing_version": a.rates.version if a.rates else None,
            "phase": a.phase,
            "number": a.number,
            "status": a.status,
            "pricing": a.pricing,
            "tokens": a.tokens,
            "total": a.total_tokens,
            "cost": a.cost_usd,
            "fallback": a.fallback,
            "failure": a.failure.category.value if a.failure else None,
        }
        for a in rec.attempts
    )
    return base.model_copy(
        update={
            "status": status,
            "models": tuple(m.provider.model_name for m in run.counselors),
            "overrun": b.overrun,
            "compacted": sum(e.type == "context.compacted" for e in rec.events),
            "candidate_ids": tuple(
                c.id for c in result.candidates if c.round == 1 and c.outcome == "success"
            ),
            "reason": reason,
            "error": error,
            "run_id": str(rec.run_id),
            "agreement": agreement,
            "decision": decision,
            "provenance": provenance,
            "answer": text if raw else None,
            "normalized": value if raw else None,
            "candidates": tuple(initial) if raw else (),
            "initial": flags,
            "answered": bool(text.strip()),
            "correct": correct,
            "invalid": invalid,
            "invariant": invariant,
            "attempts": b.consumed.provider_attempts,
            "calls": b.model_calls,
            "rounds": b.rounds_completed,
            "cache_hits": sum(o.status == "cached" for o in rec.outcomes),
            "input_tokens": b.consumed.input_tokens,
            "output_tokens": b.consumed.output_tokens,
            "known": b.consumed.cost_usd,
            "estimated": b.estimated_usd,
            "uncertain": b.uncertain.cost_usd,
            "billed": b.billed_usd,
            "complete": b.cost_complete,
            "unresolved": b.unresolved,
            "latency_ms": elapsed,
            "provider_ms": sum(a.elapsed_seconds for a in rec.attempts) * 1000,
            "overhead_ms": (time.monotonic() - start) * 1000 - elapsed,
            "attempts_detail": details,
        }
    )
