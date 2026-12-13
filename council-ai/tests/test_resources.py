"""Offline resource invariants and replayable strategy fixtures."""

import asyncio
import json
import time
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from council import (
    Budget,
    CompletionResult,
    ConversationMemory,
    Counselor,
    Message,
    MiddlewareStack,
    Orchestrator,
    ProviderConfig,
    RankedSynthesizer,
    TokenUsage,
    VotingSynthesizer,
    build_from_dict,
)
from council.agreement import Policy
from council.execution import Record, State
from council.middleware.cache_mw import CacheMiddleware
from council.providers.circuit import CircuitState
from council.providers.contracts import (
    BreakerPolicy,
    Category,
    InvalidResponse,
    NoUsableProposals,
    Rates,
    Recovery,
    Reference,
)
from council.resources import Amount, Exhausted, Ledger
from tests.conftest import MockProvider

CASES = json.loads(
    (Path(__file__).resolve().parents[2] / "benchmarks/fixtures/resources-v1.json").read_text()
)
RATES = Rates(input_usd=1, output_usd=1, version=4)


class Fixed(MockProvider):
    def estimate_input(self, messages):
        return 10


def model(name="first", rates=RATES, **cfg):
    return Fixed(ProviderConfig("mock", name, max_tokens=20, rates=rates, **cfg), response="4")


def panel(*models, policy=None, rounds=1, **kwargs):
    return Orchestrator(
        [Counselor(str(i), p) for i, p in enumerate(models)],
        rounds=rounds,
        budget=policy if policy is not None else Budget(),
        **kwargs,
    )


def ledger(**kwargs):
    return Ledger(Budget(**kwargs), uuid4(), time.monotonic(), lambda *_: None)


def ref(book):
    return Reference(
        run_id=book.run_id,
        attempt_id=uuid4(),
        call=1,
        slot=0,
        number=1,
        phase="proposal",
        provider="custom",
        model="a",
        fallback=False,
    )


def reply(usage):
    return CompletionResult("4", usage)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["case"])
async def test_replay(case):
    mode = case["mode"]
    models = [model(rates=None if mode == "unpriced" else RATES) for _ in range(case["members"])]
    orch = panel(
        *models,
        policy=Budget(**case["budget"]),
        rounds=case["rounds"],
        parallel_within_round=case["parallel"],
    )
    member = orch.counselors[0]
    if mode in ("fallback", "retry", "fail"):
        member.provider.complete = AsyncMock(
            side_effect=[ConnectionError(), reply(TokenUsage(10, 20, 30))]
        )
        if mode != "fail":
            member.recovery = Recovery(
                max_attempts=2, initial_delay=10 if mode == "retry" else 0, jitter=0
            )
        if mode == "fallback":
            member.fallback = model("backup")
    run = orch.prepare(case["input"])
    if mode == "fail":
        with pytest.raises(NoUsableProposals):
            await run.collect()
    else:
        await run.collect()
    record = run.record
    assert Record.model_validate_json(record.model_dump_json()) == record
    expected = case["expected"]
    b = record.budget
    assert record.state == expected["status"] and b.reason == expected["reason"]
    assert record.cost_complete is expected["complete"]
    assert b.active == Amount()
    assert b.consumed.provider_attempts == expected["dispatches"] == len(record.attempts)
    assert b.consumed.input_tokens == expected["input_tokens"]
    assert b.consumed.output_tokens == expected["output_tokens"]
    assert b.consumed.cost_usd == Decimal(expected["cost_usd"])
    assert b.uncertain.cost_usd == Decimal(expected["uncertain_usd"])
    if mode == "fallback":
        assert record.attempts[1].fallback
    if case["parallel"]:
        assert b.candidate_id == "r1c0" and run.result.final_response == "4"


@pytest.mark.parametrize(
    "settings",
    [
        {"max_total_tokens": -1},
        {"max_rounds": True},
        {"max_concurrent_calls": 0},
        {"max_cost_usd": "NaN"},
        {"max_cost_usd": "inf"},
        {"max_cost_usd": "-1"},
        {"max_output_tokens": 10**40},
        {"overflow": "drop_all"},
        {"queue_timeout_ms": 1},
        {"synthesis_attempts": 3, "max_provider_attempts": 2},
        {"synthesis_cost_usd": 1},
    ],
)
def test_policy(settings):
    with pytest.raises(ValidationError):
        Budget(**settings)


@pytest.mark.parametrize(
    ("key", "limit"),
    [
        ("input_tokens", 9),
        ("output_tokens", 19),
        ("total_tokens", 29),
        ("cost_usd", "0.000029999999"),
        ("provider_attempts", 0),
    ],
)
def test_atomic_rejection(key, limit):
    book = ledger(**{"max_" + key: limit})
    before = book.balance()
    with pytest.raises(Exhausted, match=key):
        book.reserve(ref(book), model(), [])
    assert book.balance() == before and not book.pending and not book.seen


def test_lifecycle():
    book = ledger(max_cost_usd="0.000030")
    other = ledger()
    a = ref(book)
    r, _ = book.reserve(a, model(), [])
    assert book.balance().cost_usd == 0
    for action in [
        lambda: other.reserve(a, model(), []),
        lambda: other.release(r),
        lambda: book.settle(r, None),
        lambda: book.release(r.model_copy()),
    ]:
        with pytest.raises(ValueError):
            action()
    book.release(r)
    assert book.balance().cost_usd == Decimal("0.000030")
    with pytest.raises(ValueError):
        book.release(r)
    with pytest.raises(ValueError):
        book.reserve(a, model(), [])
    r, _ = book.reserve(ref(book), model(), [])
    book.dispatch(r)
    with pytest.raises(ValueError):
        book.release(r)
    book.settle(r, TokenUsage(1, 1, 2))
    assert book.balance().cost_usd == Decimal("0.000028")
    with pytest.raises(ValueError):
        book.settle(r, None)


async def test_precision_billed_failure_and_retry():
    p = model()
    p.complete = AsyncMock()
    error = ConnectionError()
    error.usage = TokenUsage(billed_usd=0.000000000001)
    p.complete.side_effect = [error, reply(TokenUsage()), reply(TokenUsage())]
    orch = panel(p, policy=Budget(max_cost_usd="0.000030000001"))
    orch.counselors[0].recovery = Recovery(max_attempts=2, initial_delay=0)
    b = (await orch.deliberate("q")).execution.budget
    assert b.consumed.provider_attempts == 3 and b.billed_usd == Decimal("1e-12")
    assert b.available.cost_usd == Decimal("0.000030") and b.cost_complete


@pytest.mark.parametrize(
    "usage", [None, TokenUsage(2, 3, 5, source="estimated"), TokenUsage(0, 0, 12)]
)
async def test_uncertain_never_reused(usage):
    p = model()
    p.complete = AsyncMock(return_value=reply(usage))
    b = (await panel(p, policy=Budget(max_cost_usd="0.00003")).deliberate("q")).execution.budget
    assert b.unresolved == 1 and not b.cost_complete and b.available.cost_usd == 0
    assert b.uncertain.total_tokens == 30 and b.reason == "cost_usd"


async def test_overrun():
    p = model()
    p.complete = AsyncMock(return_value=reply(TokenUsage(10, 21, 31, billed_usd=0.2)))
    r = await panel(p, policy=Budget(max_cost_usd="0.1")).deliberate("q")
    assert r.execution.budget.overrun and r.execution.budget.available.cost_usd == 0
    assert r.execution.budget.consumed.cost_usd == Decimal("0.2")
    assert r.execution.state == State.BUDGET_EXHAUSTED
    assert any(e.type == "budget.overrun" for e in r.execution.events)


@pytest.mark.parametrize(
    "policy,reason",
    [
        (Budget(max_model_calls=0), "model_calls"),
        (Budget(max_rounds=0), "rounds"),
        (Budget(deadline_ms=0), "deadline"),
        (Budget(max_provider_attempts=1, synthesis_attempts=1), "provider_attempts"),
        (Budget(max_cost_usd="0.00003", synthesis_cost_usd="0.00001"), "cost_usd"),
    ],
)
async def test_before_proposal(policy, reason):
    p = model()
    r = await panel(p, policy=policy).deliberate("q")
    assert p.call_count == 0 and r.execution.budget.reason == reason and not r.final_response


async def test_degrade_sequential_and_stream():
    orch = panel(
        model(),
        model(),
        policy=Budget(max_model_calls=1, exhaustion="best_available"),
        memory=ConversationMemory(),
    )
    run = orch.prepare("secret")
    assert [v async for v in run.stream()] == ["4"]
    assert run.result.candidates[0].id == run.record.budget.candidate_id == "r1c0"
    assert run.result.stopping_decision is None and not orch.memory.revision
    assert "secret" not in run.record.model_dump_json()
    assert (await orch.deliberate("secret")).final_response == "4"


async def test_judge_repair_and_exhaustion():
    r = await panel(
        model(),
        model(),
        policy=Budget(max_provider_attempts=3),
        until_consensus=True,
        consensus_policy=Policy(retries=1),
    ).deliberate("q")
    assert [a.phase for a in r.execution.attempts] == ["proposal", "proposal", "judge"]
    assert r.execution.budget.reason == "provider_attempts" and not r.stopping_decision


@pytest.mark.parametrize("engine", [VotingSynthesizer(), RankedSynthesizer()])
async def test_ballots(engine):
    r = await panel(
        model(), model(), synthesis_engine=engine, policy=Budget(max_provider_attempts=3)
    ).deliberate("q")
    assert r.execution.budget.reason == "provider_attempts"
    assert r.execution.attempts[-1].phase == "synthesis"


async def test_cache_counts_calls_only():
    p = model()
    orch = panel(p, middleware=MiddlewareStack([CacheMiddleware()]))
    await orch.deliberate("q")
    orch.budget = Budget(max_provider_attempts=0, max_model_calls=2, max_cost_usd=0)
    b = (await orch.deliberate("q")).execution.budget
    assert b.model_calls == 2 and b.consumed == Amount() and p.call_count == 2


async def test_context_and_privacy():
    memory = ConversationMemory()
    memory.add_exchange("old" * 1000, "old")
    p = MockProvider(ProviderConfig("mock", "m", context_window=1500, max_tokens=20))
    r = await panel(p, policy=Budget(overflow="truncate_history"), memory=memory).deliberate(
        "present"
    )
    assert r.execution.state == State.COMPLETED
    assert sum(e.type == "context.compacted" for e in r.execution.events) == 2
    assert p.last_messages[0].role == "system" and p.last_messages[1].content == "present"
    assert "unresolved disagreements" in p.last_messages[-1].content
    run = await panel(p).deliberate("大" * 600)
    assert run.execution.budget.reason == "context" and not run.execution.attempts


def test_compact_only_redundant_proposals():
    b = ledger(overflow="compact")
    m = [Message("assistant", "x"), Message("assistant", "minority"), Message("assistant", "x")]
    assert b.compact(m) and m[0].content == "minority" and not b.compact(m)


async def test_trusted_config():
    orch = build_from_dict(
        {
            "counselors": [
                {
                    "provider": "ollama",
                    "model": "m",
                    "rates": {"input_usd": 1, "output_usd": 2},
                    "context_window": 45,
                }
            ],
            "budget": {"max_model_calls": 0},
        }
    )
    assert (await orch.deliberate("q")).execution.budget.reason == "model_calls"
    with pytest.raises(ValidationError):
        orch.budget.max_model_calls = 5


@pytest.mark.parametrize("phase", ["proposal", "judge", "synthesis"])
async def test_deadline_drains_phase(phase):
    p = model(breaker=BreakerPolicy(threshold=1))
    cleaned = asyncio.Event()
    original = p.complete

    async def hang(messages):
        if phase != "proposal" and not p.call_count:
            return await original(messages)
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    p.complete = hang
    roster = [p, model()] if phase == "judge" else [p]
    orch = panel(
        *roster,
        policy=Budget(deadline_ms=250, max_concurrent_calls=1, exhaustion="best_available"),
        until_consensus=phase == "judge",
    )
    run = orch.prepare("q")
    await asyncio.wait_for(run.collect(), 3)
    b = run.record.budget
    assert cleaned.is_set() and b.reason == "deadline"
    assert run.record.attempts[-1].phase == phase and b.unresolved == 1
    assert b.active == Amount() and not run._journal.ledger.gate.locked()
    assert p.circuit.failures == 0 and run.record.state == State.BUDGET_EXHAUSTED
    assert bool(run.result.final_response) == (phase != "proposal")
    assert [e.type for e in run.record.events if e.state == State.BUDGET_EXHAUSTED] == [
        "budget.exhausted"
    ]


async def test_expired_while_pending_and_stream_suspended():
    p = model()
    orch = panel(p, policy=Budget(deadline_ms=20000))
    run = orch.prepare("q")
    run._journal.ledger.end = time.monotonic() - 1
    await run.collect()
    assert not p.call_count and run.record.budget.reason == "deadline"
    run = orch.prepare("next")
    stream = run.stream()
    await anext(stream)
    run._journal.ledger.end = 0
    assert [v async for v in stream] == [""] and p.call_count == 1


@pytest.mark.parametrize("deadline", [False, True])
async def test_queue_cleanup(deadline):
    p = model()

    async def pause(messages):
        await asyncio.sleep(0.05)
        return reply(TokenUsage())

    p.complete = AsyncMock(side_effect=pause)
    q = model()
    policy = Budget(
        max_concurrent_calls=1,
        queue_timeout_ms=None if deadline else 0,
        deadline_ms=200 if deadline else None,
    )
    run = panel(p, q, policy=policy, parallel_within_round=True).prepare("q")
    if deadline:

        async def block(messages):
            await asyncio.Event().wait()

        p.complete = AsyncMock(side_effect=block)
    await run.collect()
    assert run.record.budget.reason == ("deadline" if deadline else "concurrency")
    assert not q.call_count and not run._journal.ledger.gate.locked()
    assert not run._journal.ledger.pending and p.complete.await_count == 1


async def test_probe_and_local_rejections():
    p = model(breaker=BreakerPolicy(threshold=1))
    breaker = p.circuit
    breaker.clock = lambda: 0
    old = breaker.admit()
    breaker.settle(breaker.admit(), Category.TIMEOUT)
    breaker.settle(old, None)
    assert breaker.state == CircuitState.OPEN
    orch = panel(p, policy=Budget(max_provider_attempts=1, max_concurrent_calls=1))
    backup = model("other")
    orch.counselors[0].fallback = backup
    orch.counselors[0].recovery = Recovery(max_attempts=2)
    run = orch.prepare("open")
    with pytest.raises(NoUsableProposals):
        await run.collect()
    assert run.record.budget.released.provider_attempts == 1 and not backup.call_count
    assert run.record.budget.available.provider_attempts == 1 and run.record.cost_complete
    breaker.clock = lambda: 100
    await panel(p, policy=Budget(max_input_tokens=0)).deliberate("reject")
    assert breaker.state == CircuitState.OPEN and not breaker.active
    started = asyncio.Event()

    async def wait(messages):
        started.set()
        await asyncio.Event().wait()

    p.complete = wait
    run = orch.prepare("probe")
    task = run.schedule()
    await asyncio.wait_for(started.wait(), 2)
    assert breaker.active == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert breaker.active == 0 and breaker.state == CircuitState.HALF_OPEN
    assert run.record.budget.uncertain.total_tokens == 30 and not run._journal.ledger.gate.locked()
    assert run.record.state == State.CANCELLED


async def test_cancel_before_transport(monkeypatch):
    p = model()
    run = panel(p, policy=Budget(max_concurrent_calls=1)).prepare("q")

    def stop(reservation):
        raise asyncio.CancelledError

    monkeypatch.setattr(run._journal.ledger, "dispatch", stop)
    with pytest.raises(asyncio.CancelledError):
        await run.collect()
    b = run.record.budget
    assert b.released.provider_attempts == 1 and b.consumed == Amount()
    assert b.cost_complete and not p.call_count


async def test_concurrent_runs_and_atomic_money():
    entered = asyncio.Event()
    proceed = asyncio.Event()
    p = model()

    async def wait(messages):
        entered.set()
        await proceed.wait()
        return reply(TokenUsage(10, 20, 30))

    p.complete = AsyncMock(side_effect=wait)
    q = model()
    orch = panel(p, q, parallel_within_round=True, policy=Budget(max_cost_usd="0.000030"))
    runs = [orch.prepare("q") for _ in range(2)]
    tasks = [r.schedule() for r in runs]
    await asyncio.wait_for(entered.wait(), 2)
    proceed.set()
    await asyncio.gather(*tasks)
    assert not q.call_count and p.complete.await_count == 2
    for run in runs:
        assert run.record.budget.reason == "cost_usd"
        assert run.record.budget.consumed.cost_usd == Decimal("0.000030")


async def test_fallback_rechecks_context_and_price():
    for backup, reason in [
        (model("backup", context_window=29), "context"),
        (model("backup", rates=None), "unknown_price"),
    ]:
        p = model()
        p.complete = AsyncMock(side_effect=ConnectionError())
        orch = panel(p, policy=Budget(max_cost_usd="0.1"))
        orch.counselors[0].fallback = backup
        orch.counselors[0].recovery = Recovery(max_attempts=2, initial_delay=0)
        r = await orch.deliberate("q")
        assert r.execution.budget.reason == reason and not backup.call_count
        assert r.execution.budget.uncertain.cost_usd == Decimal("0.00003")


async def test_abstention_is_distinct():
    p = model()
    p.complete = AsyncMock(side_effect=InvalidResponse(refused=True))
    r = await panel(p).deliberate("q")
    assert r.execution.state == State.ABSTAINED and not r.execution.cost_complete


async def test_web_rejects_budget_override():
    pytest.importorskip("fastapi")
    from fastapi import HTTPException
    from web.api.access import web_config

    for data in (
        {"budget": {"max_cost_usd": 100}},
        {"settings": {"budget": {}}},
        {"counselors": [{"rates": {}}]},
    ):
        with pytest.raises(HTTPException) as err:
            web_config(data)
        assert err.value.status_code == 422


@pytest.mark.parametrize(
    "key,limit", [("provider_attempts", 1), ("output_tokens", 20), ("total_tokens", 30)]
)
async def test_no_sleep_when_recovery_impossible(key, limit):
    p = model()
    p.complete = AsyncMock(side_effect=ConnectionError())
    orch = panel(p, policy=Budget(**{"max_" + key: limit}))
    orch.counselors[0].recovery = Recovery(max_attempts=2, initial_delay=15)
    r = await asyncio.wait_for(orch.deliberate("q"), 2)
    assert r.execution.budget.reason == key and p.complete.await_count == 1
    assert "provider.retry.scheduled" not in [e.type for e in r.execution.events]


async def test_admission_expiry_after_circuit(monkeypatch):
    p = model(breaker=BreakerPolicy(threshold=1))
    run = panel(p, policy=Budget(deadline_ms=20000)).prepare("q")
    book = run._journal.ledger

    def admit():
        book.end = 0
        return 0

    monkeypatch.setattr(p.circuit, "admit", admit)
    await run.collect()
    assert not p.call_count and not p.circuit.failures
    assert (
        run.record.budget.released.provider_attempts == 1 and run.record.budget.reason == "deadline"
    )


async def test_provider_validation():
    p = model()
    p.config.max_tokens = -1
    assert (await panel(p).deliberate("q")).execution.budget.reason == "output_tokens"
    p.config.max_tokens = 10
    p.estimate_input = lambda messages: -1
    assert (await panel(p).deliberate("q")).execution.budget.reason == "context"
    assert not p.call_count


async def test_synthesis_allowance():
    r = await panel(
        model(),
        policy=Budget(
            max_provider_attempts=2,
            synthesis_attempts=1,
            max_cost_usd="0.00006",
            synthesis_cost_usd="0.00003",
        ),
    ).deliberate("q")
    assert r.execution.state == State.COMPLETED and r.execution.budget.available.cost_usd == 0


async def test_unpriced_estimate_is_separate():
    r = await panel(model(rates=None)).deliberate("q")
    b = r.execution.budget
    assert b.estimated_usd == Decimal("0.002") and not b.cost_complete and b.unresolved == 2
    assert b.available.cost_usd is None


async def test_synchronous_result_hook_expiry_prevents_commit():
    class Expire:
        async def after_deliberation(self, query, result):
            run._journal.ledger.end = 0

    memory = ConversationMemory()
    run = panel(model(), policy=Budget(deadline_ms=10000), memory=memory).prepare("q")
    run.middleware = MiddlewareStack([Expire()])
    await run.collect()
    assert run.record.budget.reason == "deadline" and not memory.revision
    assert run.record.budget.consumed.provider_attempts == 2 and not run.result.final_response


async def test_expiry_between_reservation_and_transport(monkeypatch):
    p = model()
    run = panel(p).prepare("q")
    book = run._journal.ledger
    dispatch = book.dispatch

    def expire(r):
        book.end = 0
        dispatch(r)

    monkeypatch.setattr(book, "dispatch", expire)
    await run.collect()
    assert not p.call_count and run.record.budget.active == Amount()
    assert run.record.budget.released.total_tokens == 30 and run.record.budget.reason == "deadline"


async def test_synthesis_overrun_stops_result_middleware():
    class Unexpected:
        async def after_deliberation(self, query, result):
            pytest.fail("Published an over-budget answer")

    p = model()
    p.complete = AsyncMock(side_effect=[reply(TokenUsage()), reply(TokenUsage(10, 30, 40))])
    run = panel(p, policy=Budget(max_total_tokens=30)).prepare("q")
    run.middleware = MiddlewareStack([Unexpected()])
    await run.collect()
    assert run.record.budget.reason == "total_tokens" and run.record.budget.overrun


async def test_bounded_workers_stop_after_rejection():
    models = [model() for _ in range(20)]
    r = await panel(
        *models,
        parallel_within_round=True,
        policy=Budget(max_concurrent_calls=1, max_model_calls=1),
    ).deliberate("q")
    assert sum(p.call_count for p in models) == 1 and r.execution.budget.reason == "model_calls"


async def test_worker_error_drains_peer(monkeypatch):
    p, q = model(), model()
    started, clean = asyncio.Event(), asyncio.Event()

    async def block(messages):
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            clean.set()

    async def fail(*args, **kwargs):
        await started.wait()
        raise ValueError("middleware")

    p.complete = block
    run = panel(p, q, parallel_within_round=True).prepare("q")
    monkeypatch.setattr(run.counselors[1], "respond", fail)
    with pytest.raises(ValueError, match="middleware"):
        await asyncio.wait_for(run.collect(), 2)
    assert clean.is_set() and run.record.state == State.FAILED
    assert run.record.budget.unresolved == 1 and run.record.budget.active == Amount()


async def test_successful_vote_budget():
    r = await panel(model(), model(), synthesis_engine=VotingSynthesizer()).deliberate("q")
    assert r.final_response and r.execution.budget.consumed.provider_attempts >= 4
    assert r.execution.budget.reason is None
