"""One bounded transport loop per logical call, inside cache middleware."""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Literal
from uuid import uuid4

from ..execution import Journal, Kind, ModelCall, State, utcnow
from ..resources import Exhausted, Reservation
from ..usage import TokenUsage
from .base import BaseProvider, CompletionResult, Message
from .circuit import CircuitState
from .contracts import (
    Attempt,
    Category,
    Failure,
    InvalidResponse,
    PermanentError,
    ProviderError,
    Recovery,
    Reference,
    TransientError,
    normalize,
)


def valid_usage(value: object) -> TokenUsage | None:
    if not isinstance(value, TokenUsage):
        return None
    if not all(
        type(n) is int and 0 <= n <= 2**63 - 1
        for n in (value.prompt_tokens, value.completion_tokens, value.total_tokens)
    ):
        return None
    if value.source not in ("estimated", "reported"):
        return None
    if not all(
        type(n) in (int, float) and 0 <= n <= 1e100
        for n in (value.estimated_cost_usd, value.billed_usd if value.billed_usd is not None else 0)
    ):
        return None
    return value


def reconcile(usage: TokenUsage | None, provider: BaseProvider) -> tuple[TokenUsage | None, dict]:
    if usage is None:
        return None, {}
    rates = provider.config.rates
    cost = None
    pricing = "unknown"
    if usage.billed_usd is not None:
        cost = usage.billed_usd
        pricing = "billed"
    elif rates is not None and (
        usage.prompt_tokens + usage.completion_tokens == usage.total_tokens
    ):
        cost = (
            usage.prompt_tokens * rates.input_usd + usage.completion_tokens * rates.output_usd
        ) / 1_000_000
        pricing = "configured"
    elif usage.estimated_cost_usd:
        cost = usage.estimated_cost_usd
        pricing = "estimated"
    usage = replace(usage, estimated_cost_usd=cost or 0.0, model=provider.model_name)
    return usage, {
        "tokens": usage.source,
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "total_tokens": usage.total_tokens,
        "pricing": pricing,
        "cost_usd": cost,
        "rates": rates,
    }


def check_fallback(primary: BaseProvider, backup: BaseProvider | None, policy: Recovery) -> None:
    if backup is None:
        return
    a, b = primary.config, backup.config
    if (
        type(primary) is not type(backup)
        or a.provider != b.provider
        or a.base_url != b.base_url
        or a.api_key != b.api_key
        or a.extra != b.extra
        or a.model == b.model
        or policy.max_attempts < 2
    ):
        raise ValueError(
            "Fallback requires another explicitly approved model in the same client trust scope and at least two attempts"
        )


_TRANSITIONS: dict[CircuitState, Kind] = {
    CircuitState.OPEN: "provider.circuit.opened",
    CircuitState.CLOSED: "provider.circuit.closed",
    CircuitState.HALF_OPEN: "provider.circuit.half_open",
}


class Dispatch:
    def __init__(
        self,
        journal: Journal | None,
        call: ModelCall | None,
        policy: Recovery,
        charge: Callable[[TokenUsage], None],
        *,
        judge: bool = False,
    ):
        self.ledger = journal.ledger if journal else None
        self.journal = journal
        self.run_id = journal.run_id if journal else uuid4()
        self.call = call or ModelCall(slot=0, call=1)
        self.policy = policy
        self.charge = charge
        self.phase: Literal["proposal", "judge", "synthesis"] = (
            "judge"
            if judge
            else ("synthesis" if journal and journal.state == State.SYNTHESIZING else "proposal")
        )
        self.started = False

    def emit(self, kind: Kind, payload: Reference) -> None:
        if self.journal:
            self.journal.emit(kind, payload)

    async def execute(
        self, primary: BaseProvider, messages: list[Message], backup: BaseProvider | None
    ) -> CompletionResult:
        if self.started:
            raise RuntimeError("Only the recovery policy may repeat a transport call")
        self.started = True
        policy = self.policy
        for number in range(1, policy.max_attempts + 1):
            provider = backup if backup and number == policy.max_attempts else primary
            ref = Reference(
                run_id=self.run_id,
                call=self.call.call,
                slot=self.call.slot,
                attempt_id=uuid4(),
                number=number,
                phase=self.phase,
                provider=provider.provider_name
                if provider.provider_name
                in {"openai", "anthropic", "google", "ollama", "openrouter"}
                else "custom",
                model=provider.scope,
                fallback=provider is not primary,
            )
            if ref.fallback:
                self.emit("provider.fallback.started", ref)
            try:
                return await self._attempt(provider, messages, ref)
            except ProviderError as error:
                failure = error.failure
                if (
                    number == policy.max_attempts
                    or not failure.retryable
                    or failure.category not in policy.retryable
                ):
                    raise
                delay = policy.delay(number, failure.retry_after, random.random())
                if delay is None:
                    raise
                if self.ledger:
                    self.ledger.check_retry(ref, delay)
                self.emit("provider.retry.scheduled", ref)
                await asyncio.sleep(delay)
        raise AssertionError("No attempt configured")

    async def _attempt(
        self, provider: BaseProvider, messages: list[Message], ref: Reference
    ) -> CompletionResult:
        ledger = self.ledger
        if not ledger:
            return await self._send(provider, messages, ref, None)
        await ledger.acquire()
        try:
            reservation, prepared = ledger.reserve(ref, provider, messages)
            try:
                return await self._send(provider, prepared, ref, reservation)
            finally:
                if reservation.reservation_id in ledger.pending:
                    ledger.release(reservation)
        finally:
            if ledger.gate:
                ledger.gate.release()

    async def _send(
        self,
        provider: BaseProvider,
        messages: list[Message],
        ref: Reference,
        reservation: Reservation | None,
    ) -> CompletionResult:
        start = utcnow()
        tick = time.monotonic()
        self.emit("provider.attempt.started", ref)
        breaker = provider.circuit
        ticket = 0
        if breaker:
            before = breaker.state
            admission = breaker.admit()
            if admission is None:
                failure = Failure(**ref.model_dump(), category=Category.OPEN, retryable=False)
                self._finish(
                    ref,
                    start,
                    tick,
                    "rejected",
                    failure,
                    {"tokens": "not_dispatched", "pricing": "not_dispatched"},
                )
                raise PermanentError(failure)
            ticket = admission
            if before != breaker.state:
                self.emit(_TRANSITIONS[breaker.state], ref)
        status: Literal["success", "cancelled", "failed", "timed_out"] = "cancelled"
        problem: Failure | None = None
        usage = None
        result = None
        try:
            ledger = self.ledger

            async def invoke() -> CompletionResult:
                if ledger and reservation:
                    ledger.dispatch(reservation)
                return await provider.complete(messages)

            timeout = self.policy.attempt_timeout or provider.config.request_timeout
            if ledger:
                timeout = min(timeout, provider.config.request_timeout)
                left = ledger.remaining()
                if left is not None:
                    timeout = min(timeout, left)
            result = await asyncio.wait_for(invoke(), timeout)
            if not isinstance(result, CompletionResult):
                raise InvalidResponse()
            usage = valid_usage(result.usage)
            if (
                not isinstance(result.text, str)
                or not result.text.strip()
                or result.usage is not None
                and usage is None
            ):
                raise InvalidResponse(usage)
            status = "success"
        except Exhausted:
            raise
        except Exception as exc:  # noqa: BLE001 - single provider exception boundary
            usage = valid_usage(getattr(exc, "usage", None))
            if self.ledger and self.ledger.remaining() == 0:
                self.ledger.reject("deadline", ref)
            problem = normalize(exc, ref)
            status = "timed_out" if problem.category == Category.TIMEOUT else "failed"
        finally:
            if breaker:
                before = breaker.state
                breaker.settle(
                    ticket, problem.category if problem else None, cancelled=status == "cancelled"
                )
                if before != breaker.state:
                    self.emit(_TRANSITIONS[breaker.state], ref)
            if self.ledger and reservation and reservation.reservation_id in self.ledger.dispatched:
                self.ledger.settle(reservation, usage)
            charged, fields = reconcile(usage, provider)
            if charged is not None:
                self.charge(charged)
            self._finish(ref, start, tick, status, problem, fields)
        if problem:
            raise (TransientError if problem.retryable else PermanentError)(problem)
        assert result is not None
        return CompletionResult(
            text=result.text, usage=charged, fallback=ref.fallback, origin=ref.attempt_id
        )

    def _finish(
        self, ref: Reference, start, tick: float, status, failure: Failure | None, fields: dict
    ) -> None:
        if self.journal is None:
            return
        attempt = Attempt(
            **ref.model_dump(),
            started_at=start,
            completed_at=utcnow(),
            elapsed_seconds=time.monotonic() - tick,
            status=status,
            failure=failure,
            cache="miss" if self.cached else "disabled",
            **fields,
        )
        events: dict[str, Kind] = {
            "success": "provider.attempt.completed",
            "failed": "provider.attempt.failed",
            "cancelled": "provider.attempt.cancelled",
            "timed_out": "provider.attempt.timed_out",
            "rejected": "provider.attempt.rejected",
        }
        self.journal.attempts.append(attempt)
        self.emit(events[status], attempt)
        self.emit("usage.reconciled", attempt)

    cached: bool = False
