"""Behavioral tests for the shared execution path. No network access."""

import asyncio
import logging
from contextlib import aclosing
from uuid import uuid4

import pytest
from pydantic import ValidationError

from council import CompletionResult, ConversationMemory, MiddlewareStack, Orchestrator, TokenUsage
from council.execution import Record, State
from council.memory import StaleHistory
from council.middleware.cache_mw import CacheMiddleware
from council.middleware.logging_mw import LoggingMiddleware
from council.providers.contracts import Category, NoUsableProposals, ProviderError
from council.synthesis import build_synthesis_engine


def check_record(record, state):
    assert record.state == state
    assert record.completed_at >= record.created_at
    assert Record.model_validate_json(record.model_dump_json()) == record
    assert {event.run_id for event in record.events} == {record.run_id}
    assert [e.sequence for e in record.events] == list(range(1, record.sequence + 1))
    terminal = [
        e for e in record.events if e.type in {"run.failed", "run.completed", "run.cancelled"}
    ]
    assert terminal == [record.events[-1]]


async def test_contract(make_counselor):
    orch = Orchestrator([make_counselor()])
    correlation = uuid4()
    run = orch.prepare("question", request_id=correlation)
    for state in (State.COMPLETED, State.VERIFYING, State.DELIBERATING):
        with pytest.raises(ValueError):
            run._journal.transition(state)
    orch.rounds = 5
    result = await run.collect()
    assert result.rounds_completed == 2
    record = result.execution
    assert record.request_id == correlation
    check_record(record, State.COMPLETED)
    assert [e.state for e in record.events if e.type == "run.state.changed"] == [
        State.EXECUTING,
        State.DELIBERATING,
        State.DELIBERATING,
        State.SYNTHESIZING,
    ]
    with pytest.raises(ValidationError):
        record.events[0].sequence = 100
    with pytest.raises(ValidationError):
        record.settings.rounds = 12
    with pytest.raises(ValueError):
        await run.collect()
    with pytest.raises(ValueError):
        run._journal.transition(State.FAILED)
    with pytest.raises(ValueError):
        run._journal.emit("run.completed")


@pytest.mark.parametrize("shared", [True, False])
async def test_concurrent_accounting(make_counselor, shared):
    member = make_counselor()
    first = asyncio.Event()
    release = asyncio.Event()

    async def complete(messages):
        key = messages[1].content
        if key == "a" and len(messages) > 2:
            first.set()
            await release.wait()
        return CompletionResult(key, TokenUsage(total_tokens=1 if key == "a" else 9))

    member.provider.complete = complete
    orch = Orchestrator([member], rounds=1, memory=None if shared else ConversationMemory())
    other = orch if shared else Orchestrator([member], rounds=1, memory=ConversationMemory())
    task = asyncio.create_task(orch.deliberate("a"))
    await first.wait()
    b = await other.deliberate("b")
    release.set()
    a = await task
    for result, expected in [(a, 2), (b, 18)]:
        check_record(result.execution, State.COMPLETED)
        assert result.usage[0].usage.total_tokens == expected
        assert result.final_response == result.query
    assert a.execution.run_id != b.execution.run_id
    assert a.execution.request_id != b.execution.request_id
    assert member.get_usage() is None
    if not shared:
        assert a.execution.session_id != b.execution.session_id
        assert [m.content for m in orch.memory.get_context()] == ["a", "a"]
        assert [m.content for m in other.memory.get_context()] == ["b", "b"]


async def test_session_conflict(make_counselor):
    memory = ConversationMemory()
    orch = Orchestrator([make_counselor()], rounds=1, memory=memory)
    stale = orch.prepare("stale")
    stream = stale.stream()
    await anext(stream)
    await orch.deliberate("new")
    with pytest.raises(StaleHistory):
        await anext(stream)
    check_record(stale.record, State.FAILED)
    assert memory.revision == 1
    assert memory.get_context()[0].content == "new"


async def test_pending_and_close(make_counselor):
    orch = Orchestrator([make_counselor()], memory=ConversationMemory())
    pending = orch.prepare("pending")
    pending.cancel_pending()
    with pytest.raises(asyncio.CancelledError):
        await pending.collect()
    check_record(pending.record, State.CANCELLED)
    assert not pending.record.outcomes
    run = orch.prepare("close")
    async with aclosing(run.stream()) as stream:
        await anext(stream)
    check_record(run.record, State.CANCELLED)
    assert not orch.memory.get_context()


@pytest.mark.parametrize(("stage", "parallel"), [(1, True), (2, False), (3, False)])
async def test_cancel_in_flight(make_counselor, stage, parallel):
    entered = asyncio.Event()
    tasks = set()
    calls = 0

    async def complete(messages):
        nonlocal calls
        calls += 1
        if calls >= stage:
            tasks.add(asyncio.current_task())
            if not parallel or len(tasks) == 2:
                entered.set()
            await asyncio.Event().wait()
        return CompletionResult("ok")

    c = make_counselor()
    c.provider.complete = complete
    memory = ConversationMemory()
    orch = Orchestrator(
        [c, c] if parallel else [c], rounds=2, memory=memory, parallel_within_round=parallel
    )
    run = orch.prepare("cancel")
    task = asyncio.create_task(run.collect())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    check_record(run.record, State.CANCELLED)
    assert all(t.done() for t in tasks)
    assert sum(o.status == "cancelled" for o in run.record.outcomes) == len(tasks)
    assert memory.revision == 0
    assert run.record.events[-2].state == (State.SYNTHESIZING if stage == 3 else State.DELIBERATING)


@pytest.mark.parametrize("strategy", ["single", "ranked", "voting", "consensus"])
@pytest.mark.parametrize("parallel", [True, False])
async def test_parity(make_counselor, strategy, parallel):
    orch = Orchestrator(
        [make_counselor("A", "YES"), make_counselor("B", "YES")],
        until_consensus=True,
        parallel_within_round=parallel,
        synthesis_engine=build_synthesis_engine(strategy),
    )
    result = await orch.deliberate("q")
    items = [v async for v in orch.deliberate_stream("q")]
    assert items == [*result.turns, result.final_response]
    assert len(result.execution.outcomes) >= 4
    assert sum(u.usage.total_tokens for u in result.usage) == 30 * len(result.execution.outcomes)


async def test_cache_usage(make_counselor):
    c = make_counselor()
    responses = iter([CompletionResult("ok"), CompletionResult("ok", TokenUsage())])

    async def complete(messages):
        return next(responses)

    c.provider.complete = complete
    orch = Orchestrator([c], rounds=1, middleware=MiddlewareStack([CacheMiddleware()]))
    result = await orch.deliberate("q")
    assert [o.total_tokens for o in result.execution.outcomes] == [None, 0]
    assert [o.status for o in result.execution.outcomes] == ["unknown", "reported"]
    cached = await orch.deliberate("q")
    assert [o.status for o in cached.execution.outcomes] == ["cached", "cached"]
    assert not cached.usage and cached.total_cost_usd == 0


async def test_redaction_and_failures(make_counselor, caplog):
    secret = "credential-canary"
    bad = make_counselor()
    bad.provider.config.api_key = secret
    bad.provider.config.model = secret

    async def broken(messages):
        raise RuntimeError(secret)

    bad.provider.complete = broken
    orch = Orchestrator(
        [make_counselor(), bad], rounds=1, middleware=MiddlewareStack([LoggingMiddleware()])
    )
    with caplog.at_level(logging.INFO, logger="council"):
        result = await orch.deliberate(secret)
    check_record(result.execution, State.PARTIALLY_COMPLETED)
    assert secret not in result.execution.model_dump_json() + caplog.text
    run = Orchestrator([bad, bad], rounds=1, memory=ConversationMemory()).prepare("q")
    with pytest.raises(NoUsableProposals) as error:
        await run.collect()
    assert secret not in str(error.value) + run.record.model_dump_json()
    assert not any(attempt.phase == "synthesis" for attempt in run.record.attempts)
    check_record(run.record, State.FAILED)
    assert [o.status for o in run.record.outcomes] == ["failed"] * 2
    assert run.memory.revision == 0


async def test_malformed_synthesis(make_counselor):
    c = make_counselor()
    responses = iter([CompletionResult("ok"), None])

    async def complete(messages):
        return next(responses)

    c.provider.complete = complete
    run = Orchestrator([c], rounds=1, memory=ConversationMemory()).prepare("q")
    with pytest.raises(ProviderError) as error:
        await run.collect()
    assert error.value.failure.category == Category.INVALID_RESPONSE
    check_record(run.record, State.FAILED)
    assert run.memory.revision == 0


async def test_cancel_before_first_tick(make_counselor):
    run = Orchestrator([make_counselor()]).prepare("q")
    task = run.schedule()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    check_record(run.record, State.CANCELLED)
    assert not run.record.outcomes


async def test_bounded_journal(make_counselor):
    record = (await Orchestrator([make_counselor()], rounds=110).deliberate("q")).execution
    assert len(record.events) == 512
    assert record.events[0].sequence == record.sequence - 511
    assert record.events[-1].type == "run.completed"
    assert len(record.outcomes) == 111


async def test_one_cancelled_run_does_not_reset_other(make_counselor):
    c = make_counselor()
    started = asyncio.Event()

    async def complete(messages):
        if messages[1].content == "cancel":
            started.set()
            await asyncio.Event().wait()
        return CompletionResult("good", TokenUsage(total_tokens=4))

    c.provider.complete = complete
    orch = Orchestrator([c], rounds=1, memory=ConversationMemory())
    run = orch.prepare("cancel")
    task = run.schedule()
    await started.wait()
    other = await orch.deliberate("keep")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    check_record(run.record, State.CANCELLED)
    assert other.usage[0].usage.total_tokens == 8
    assert orch.memory.revision == 1
    assert orch.memory.get_context()[0].content == "keep"
