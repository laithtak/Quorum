"""Deterministic fault injection for transport, lifecycle and accounting contracts."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from council import (
    CompletionResult,
    ConversationMemory,
    Counselor,
    MiddlewareStack,
    Orchestrator,
    ProviderConfig,
    TokenUsage,
)
from council.agreement import Decision
from council.execution import Record, State
from council.middleware.cache_mw import CacheMiddleware
from council.middleware.retry_mw import RetryMiddleware
from council.providers.circuit import Circuit, CircuitState
from council.providers.contracts import (
    BreakerPolicy,
    Category,
    InvalidResponse,
    NoUsableProposals,
    ProviderError,
    Rates,
    Recovery,
    Reference,
    normalize,
    retry_after,
)
from tests.conftest import MockProvider

CASES = json.loads(
    (
        Path(__file__).resolve().parents[2] / "benchmarks/fixtures/provider-reliability-v1.json"
    ).read_text()
)
SECRET = "private-test-canary"


class SDKError(Exception):
    def __init__(self, status, *, code=None, after=None, usage=None):
        super().__init__(SECRET)
        self.status_code = status
        self.code = code
        self.response = SimpleNamespace(headers={"Retry-After": after, "Authorization": SECRET})
        self.usage = usage


def success(usage=None):
    return CompletionResult("answer", usage or TokenUsage(1, 2, 3))


def scripted(*steps, model="primary", **kwargs):
    p = MockProvider(ProviderConfig("mock", model, **kwargs))
    p.complete = AsyncMock(side_effect=steps)
    return p


def recovery(n=2):
    return Recovery(max_attempts=n, initial_delay=0)


@pytest.mark.parametrize("case", CASES, ids=lambda x: x["case"])
async def test_reliability_cases(case, monkeypatch, caplog):
    name = case["case"]
    error = ConnectionError(SECRET)
    steps = {
        "auth": [SDKError(401)],
        "rate_limit": [SDKError(429, after="0"), success(), success()],
        "billed_retry": [
            SDKError(503, usage=TokenUsage(1, 2, 3, billed_usd=0.25)),
            success(),
            success(),
        ],
        "failed_fallback": [error],
        "synthesis": [success(), SDKError(403)],
        "partial": [success(), success()],
        "judge": [success(), SDKError(401), success()],
        "unknown": [CompletionResult("opaque"), success()],
    }.get(name, [error, success(), success()])
    primary = scripted(*steps, api_key=SECRET)
    c = Counselor("one", primary, recovery=recovery())
    members = [c]
    if name == "failed_fallback":
        c.fallback = scripted(SDKError(503), model="backup", api_key=SECRET)
    if name in ("partial", "judge"):
        members.append(Counselor("two", scripted(success() if name == "judge" else error)))
    memory = ConversationMemory()
    run = Orchestrator(members, rounds=1, memory=memory, until_consensus=name == "judge").prepare(
        SECRET
    )
    if name == "cancel_recovery":
        entered = asyncio.Event()

        async def wait(delay):
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr("council.providers.runner.asyncio.sleep", wait)
        task = run.schedule()
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert primary.complete.await_count == 1
    elif case["status"] == "failed":
        with pytest.raises((NoUsableProposals, ProviderError)) as exc:
            await run.collect()
        assert SECRET not in str(exc.value)
    else:
        await run.collect()
    record = run.record
    assert record.state.value == case["status"]
    assert [a.status for a in record.attempts] == case["attempts"]
    assert [a.total_tokens for a in record.attempts] == case["tokens"]
    assert sum(cu.usage.total_tokens for cu in run.result.usage) == sum(
        t or 0 for t in case["tokens"]
    )
    assert len({a.attempt_id for a in record.attempts}) == len(record.attempts)
    assert all(a.run_id == record.run_id and a.elapsed_seconds >= 0 for a in record.attempts)
    assert SECRET not in record.model_dump_json() + caplog.text
    assert Record.model_validate_json(record.model_dump_json()) == record
    assert [e.sequence for e in record.events] == list(range(1, record.sequence + 1))
    assert sum(e.type == "usage.reconciled" for e in record.events) == len(record.attempts)
    assert (
        sum(e.type in ("run.failed", "run.completed", "run.cancelled") for e in record.events) == 1
    )
    if name == "judge":
        assert record.attempts[2].phase == "judge"
        assert run.result.stopping_decision == Decision.INDETERMINATE
        assert record.assessments[0].verification == "not_performed"
    if name == "billed_retry":
        assert run.result.total_cost_usd == 0.25
        assert record.attempts[0].pricing == "billed"
    if name == "failed_fallback":
        assert record.attempts[-1].fallback
    if name == "partial":
        assert all(
            "unable to respond" not in m.content for m in primary.complete.await_args.args[0]
        )
    if name == "synthesis":
        assert record.attempts[-1].phase == "synthesis"
    if case["status"] in ("failed", "cancelled") or name == "judge":
        assert memory.revision == 0


@pytest.mark.parametrize(
    ("exc", "category"),
    [
        (SDKError(401), Category.AUTHENTICATION),
        (SDKError(403), Category.AUTHORIZATION),
        (SDKError(400), Category.INVALID_REQUEST),
        (SDKError(404), Category.CONFIGURATION),
        (SDKError(429), Category.RATE_LIMIT),
        (SDKError(429, code="insufficient_quota"), Category.QUOTA),
        (SDKError(400, code="context_length_exceeded"), Category.CONTEXT),
        (SDKError(400, code="unsupported_parameter"), Category.UNSUPPORTED),
        (SDKError(503), Category.UNAVAILABLE),
        (SDKError(408), Category.TIMEOUT),
        (InvalidResponse(), Category.INVALID_RESPONSE),
        (InvalidResponse(refused=True), Category.REFUSAL),
        (httpx.ConnectError(SECRET), Category.CONNECTION),
        (RuntimeError(SECRET), Category.UNKNOWN),
    ],
)
def test_mapping(exc, category):
    ref = Reference(
        run_id=uuid4(),
        attempt_id=uuid4(),
        number=1,
        slot=0,
        call=1,
        phase="proposal",
        provider="test",
        model="sample",
        fallback=False,
    )
    failure = normalize(exc, ref)
    assert failure.category == category
    assert SECRET not in failure.model_dump_json()
    assert failure.retryable == (
        category
        in {Category.CONNECTION, Category.UNAVAILABLE, Category.RATE_LIMIT, Category.TIMEOUT}
    )


def test_backoff_and_limits():
    policy = Recovery(initial_delay=2, multiplier=2, max_delay=5, jitter=0.5)
    assert policy.delay(1, None, 1) == 1
    assert policy.delay(2, None, 0) == 4
    assert policy.delay(3, 4, 1) == 4
    assert policy.delay(7, None, 0) == 5
    assert policy.delay(1, 6, 0) is None
    assert retry_after("invalid") is None
    assert retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 0
    with pytest.raises(ValidationError):
        Recovery(max_attempts=9)


async def test_retry_after(monkeypatch):
    clock = AsyncMock()
    monkeypatch.setattr("council.providers.runner.asyncio.sleep", clock)
    p = scripted(SDKError(429, after="4"), SDKError(503, after="45"), success())
    run = Orchestrator([Counselor("c", p, recovery=recovery(3))], rounds=1).prepare("q")
    with pytest.raises(NoUsableProposals):
        await run.collect()
    clock.assert_awaited_once_with(4)
    assert p.complete.await_count == 2
    assert run.record.attempts[-1].failure.retry_after == 45


async def test_timeout_drains_child():
    cleaned = asyncio.Event()

    async def block(messages):
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    provider = MockProvider()
    provider.complete = block
    run = Orchestrator(
        [Counselor("c", provider, recovery=Recovery(attempt_timeout=0.03))], rounds=1
    ).prepare("q")
    with pytest.raises(NoUsableProposals):
        await run.collect()
    assert cleaned.is_set()
    assert run.record.attempts[0].status == "timed_out"
    assert not run.record.cost_complete


async def test_breaker_recovery_and_probe_admission():
    clock = [0]
    p = MockProvider()
    breaker = Circuit(BreakerPolicy(threshold=1, recovery_seconds=1), clock=lambda: clock[0])
    p.circuit = breaker
    started, release = asyncio.Event(), asyncio.Event()

    async def complete(messages):
        if not clock[0]:
            raise ConnectionError()
        started.set()
        await release.wait()
        return success()

    p.complete = complete
    orch = Orchestrator([Counselor("c", p)], rounds=1)
    a = orch.prepare("a")
    with pytest.raises(NoUsableProposals):
        await a.collect()
    assert breaker.state == CircuitState.OPEN
    assert "provider.circuit.opened" in {e.type for e in a.record.events}
    b = orch.prepare("b")
    with pytest.raises(NoUsableProposals):
        await b.collect()
    assert b.record.attempts[0].pricing == "not_dispatched"
    clock[0] = 2
    probe = orch.prepare("probe")
    task = probe.schedule()
    await started.wait()
    assert breaker.state == CircuitState.HALF_OPEN
    blocked = orch.prepare("another")
    with pytest.raises(NoUsableProposals):
        await blocked.collect()
    assert blocked.record.attempts[0].status == "rejected"
    release.set()
    await task
    assert breaker.state == CircuitState.CLOSED
    assert {"provider.circuit.half_open", "provider.circuit.closed"} <= {
        e.type for e in probe.record.events
    }


def test_breaker_scope_and_cancellation():
    policy = BreakerPolicy(threshold=1)
    a, b = [MockProvider(ProviderConfig("mock", "v1", breaker=policy)) for _ in range(2)]
    a.circuit.settle(a.circuit.admit(), None, cancelled=True)
    a.circuit.settle(a.circuit.admit(), Category.INVALID_REQUEST)
    assert a.circuit.state == CircuitState.CLOSED
    ticket = a.circuit.admit()
    a.circuit.settle(ticket, Category.UNAVAILABLE)
    a.circuit.settle(ticket, None)
    assert a.circuit.state == CircuitState.OPEN and b.circuit.state == CircuitState.CLOSED


async def test_fallback_and_cost():
    primary = scripted(ConnectionError(), success())
    backup = scripted(success(), model="backup", rates=Rates(input_usd=1, output_usd=2))
    c = Counselor("c", primary, recovery=recovery(), fallback=backup)
    result = await Orchestrator([c], rounds=1).deliberate("q")
    first, second, final = result.execution.attempts
    assert first.call == second.call and second.number == 2 and second.fallback
    assert first.model != second.model and final.model == first.model
    assert result.candidates[0].model == "backup"
    assert second.cost_usd == 5e-6 and second.pricing == "configured"
    assert final.cost_usd is None and final.pricing == "unknown"
    assert {row.model for row in result.usage} == {"backup", "primary"}
    assert any(e.type == "provider.fallback.started" for e in result.execution.events)


@pytest.mark.parametrize(
    "settings",
    [
        {"model": "primary"},
        {"model": "b", "api_key": SECRET},
        {"model": "b", "base_url": "https://example.invalid"},
    ],
)
async def test_invalid_backup(settings):
    primary = scripted(success())
    c = Counselor("c", primary, recovery=recovery(), fallback=scripted(success(), **settings))
    with pytest.raises(ValueError, match="Fallback"):
        await c.respond([])
    primary.complete.assert_not_awaited()


async def test_retry_layer_conflict():
    p = scripted(success())
    c = Counselor("c", p, recovery=recovery(), middleware=MiddlewareStack([RetryMiddleware()]))
    with pytest.raises(ValueError, match="retry owner"):
        await c.respond([])
    p.complete.assert_not_awaited()


async def test_refusal_and_known_zero():
    p = scripted(InvalidResponse(TokenUsage(billed_usd=0.0), refused=True))
    result = await Orchestrator([Counselor("c", p, recovery=recovery())], rounds=1).deliberate("q")
    assert result.execution.state == State.ABSTAINED
    assert result.execution.events[-1].type == "run.abstained"
    assert result.execution.cost_complete and not result.final_response
    assert len(result.execution.attempts) == 1


async def test_cache_isolation_and_invalid_response():
    p = scripted(
        CompletionResult("", TokenUsage(total_tokens=2)), success(), success(), success(), success()
    )
    stack = MiddlewareStack([CacheMiddleware()])
    orch = Orchestrator([Counselor("c", p)], rounds=1, middleware=stack)
    with pytest.raises(NoUsableProposals):
        await orch.deliberate("q")
    await orch.deliberate("q")
    cached = await orch.deliberate("q")
    assert not cached.execution.attempts
    assert all(o.status == "cached" for o in cached.execution.outcomes)
    p.config.temperature = 0.1
    await orch.deliberate("q")
    assert p.complete.await_count == 5
    other = scripted(success(), success(), api_key=SECRET)
    await Orchestrator([Counselor("c", other)], rounds=1, middleware=stack).deliberate("q")
    assert other.complete.await_count == 2


async def test_duplicate_voting_identity():
    c = Counselor("same", MockProvider())
    with pytest.raises(ValueError, match="Duplicate"):
        await Orchestrator([c, c], until_consensus=True).deliberate("q")


async def test_estimate_and_retry_exhaustion():
    p = scripted(ConnectionError(), ConnectionError(), ConnectionError())
    run = Orchestrator([Counselor("one", p, recovery=recovery(3))], rounds=1).prepare("q")
    with pytest.raises(NoUsableProposals):
        await run.collect()
    assert [a.number for a in run.record.attempts] == [1, 2, 3]
    usage = TokenUsage(total_tokens=3, estimated_cost_usd=0.5, source="estimated")
    result = await Orchestrator(
        [Counselor("two", scripted(success(usage), success()))], rounds=1
    ).deliberate("q")
    assert result.execution.attempts[0].tokens == "estimated"
    assert result.execution.attempts[0].pricing == "estimated"


@pytest.mark.parametrize("backend", ["memory", "disk"])
async def test_cache_provenance(backend, tmp_path):
    c = Counselor("c", MockProvider())
    orch = Orchestrator(
        [c], rounds=1, middleware=MiddlewareStack([CacheMiddleware(backend, str(tmp_path))])
    )
    first = await orch.deliberate("q")
    second = await orch.deliberate("q")
    assert not second.execution.attempts
    assert [o.origin for o in second.execution.outcomes] == [
        a.attempt_id for a in first.execution.attempts
    ]
    c.provider.config.base_url = "https://example.invalid"
    third = await orch.deliberate("q")
    assert len(third.execution.attempts) == 2


@pytest.mark.parametrize("provider_name", ["openai", "openrouter", "ollama", "anthropic", "google"])
async def test_adapter_transport(provider_name, monkeypatch):
    from council.providers import create_provider

    client = create_provider(
        ProviderConfig(provider_name, "fake", api_key=SECRET, connect_timeout=2, request_timeout=20)
    )
    if provider_name == "google":
        target = client._client.aio.models
        method = "generate_content"
        response = SimpleNamespace(
            text="answer",
            usage_metadata=SimpleNamespace(
                prompt_token_count=1, candidates_token_count=2, total_token_count=3
            ),
        )
    else:
        assert client._client.max_retries == 0
        assert client._client.timeout.connect == 2
        assert client._client.timeout.read == 20
        method = "create"
        if provider_name == "anthropic":
            target = client._client.messages
            response = SimpleNamespace(
                content=[SimpleNamespace(text="answer")],
                usage=SimpleNamespace(input_tokens=1, output_tokens=2),
            )
        else:
            target = client._client.chat.completions
            response = SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="answer"))],
                usage=SimpleNamespace(prompt_tokens=1, completion_tokens=2, total_tokens=3),
            )
    mock = AsyncMock(return_value=response)
    monkeypatch.setattr(target, method, mock)
    result = await Orchestrator([Counselor("c", client)], rounds=1).deliberate("q")
    assert mock.await_count == 2
    assert all(a.total_tokens == 3 and a.cost_usd is None for a in result.execution.attempts)


async def test_actual_sdk_errors():
    import anthropic
    import openai
    from google.genai.errors import ClientError

    request = httpx.Request("POST", "https://example.invalid")
    response = httpx.Response(429, request=request, headers={"Retry-After": "2"})
    for error in (
        openai.RateLimitError(SECRET, response=response, body={}),
        anthropic.RateLimitError(SECRET, response=response, body={}),
        ClientError(429, {"error": {"message": SECRET}}),
    ):
        run = Orchestrator([Counselor("c", scripted(error))], rounds=1).prepare("q")
        with pytest.raises(NoUsableProposals):
            await run.collect()
        assert run.record.attempts[0].failure.category == Category.RATE_LIMIT
        assert SECRET not in run.record.model_dump_json()


def test_api_failure_redaction(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from web.api.main import app

    p = scripted(SDKError(401), SDKError(401))
    monkeypatch.setattr(
        "web.api.session.build_from_dict", lambda cfg: Orchestrator([Counselor("c", p)], rounds=1)
    )
    with TestClient(app) as client:
        sid = client.post("/api/council/configure", json={"config": {}}).json()["session_id"]
        response = client.post("/api/council/ask", json={"session_id": sid, "query": "q"})
        assert response.status_code == 502 and SECRET not in response.text
        with client.websocket_connect(f"/ws/{sid}") as socket:
            socket.send_json({"query": "q"})
            assert socket.receive_json()["type"] == "turn"
            assert socket.receive_json() == {
                "type": "error",
                "message": "Provider execution failed",
            }
