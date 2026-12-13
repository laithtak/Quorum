"""One synchronous reservation owner per asyncio run. No transport awaits in mutations."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from decimal import ROUND_CEILING, Decimal, localcontext
from typing import Annotated, Literal, NoReturn
from uuid import UUID, uuid4

from pydantic import Field, model_validator

from .providers.base import BaseProvider, Message
from .providers.contracts import Contract, Rates, Reference
from .usage import TokenUsage

Limit = Annotated[int, Field(strict=True, ge=0, le=10**12)]
Money = Annotated[Decimal, Field(ge=0, le=10**9, decimal_places=12)]
Reason = Literal[
    "cost_usd",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "model_calls",
    "provider_attempts",
    "rounds",
    "context",
    "deadline",
    "unknown_price",
    "concurrency",
]


class Budget(Contract):
    max_cost_usd: Money | None = None
    max_input_tokens: Limit | None = None
    max_output_tokens: Limit | None = None
    max_total_tokens: Limit | None = None
    max_provider_attempts: Limit | None = None
    max_model_calls: Limit | None = None
    max_rounds: Limit | None = None
    deadline_ms: Limit | None = None
    max_concurrent_calls: int | None = Field(default=None, strict=True, ge=1, le=1024)
    queue_timeout_ms: Limit | None = None
    context_window: Limit | None = None
    overflow: Literal["reject", "truncate_history", "compact"] = "reject"
    exhaustion: Literal["stop", "best_available"] = "stop"
    synthesis_attempts: Limit = 0
    synthesis_cost_usd: Money = Decimal(0)

    @model_validator(mode="after")
    def coherent(self) -> Budget:
        if self.queue_timeout_ms is not None and self.max_concurrent_calls is None:
            raise ValueError("Queue timeout needs a concurrency limit")
        if self.synthesis_attempts and (
            self.max_provider_attempts is None
            or self.synthesis_attempts > self.max_provider_attempts
        ):
            raise ValueError("Invalid synthesis attempt allowance")
        if self.synthesis_cost_usd and (
            self.max_cost_usd is None or self.synthesis_cost_usd > self.max_cost_usd
        ):
            raise ValueError("Invalid synthesis cost allowance")
        return self


class Exhausted(Exception):
    """Local admission stop. Never normalize as a provider failure."""


class Amount(Contract):
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal = Decimal(0)
    provider_attempts: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def plus(self, other: Amount, sign: int = 1) -> Amount:
        with localcontext() as ctx:
            ctx.prec = 150
            return Amount(**{k: v + sign * getattr(other, k) for k, v in self.model_dump().items()})


class Balance(Contract):
    cost_usd: Decimal | None
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    provider_attempts: int | None
    model_calls: int | None
    rounds: int | None


class Reservation(Contract):
    run_id: UUID
    attempt_id: UUID
    reservation_id: UUID = Field(default_factory=uuid4)
    reserved: Amount
    rates: Rates | None


class ResourceEvent(Contract):
    remaining_ms: int | None
    attempt_id: UUID | None = None
    reservation_id: UUID | None = None
    reason: Reason | None = None
    reserved: Amount | None = None
    consumed: Amount | None = None
    available: Balance
    pricing: Literal["configured", "unknown", "estimated", "billed"] | None = None
    removed: int = 0
    rates_version: int | None = None


class BudgetSummary(Contract):
    policy: Budget
    consumed: Amount
    uncertain: Amount
    active: Amount
    released: Amount
    available: Balance
    billed_usd: Decimal
    estimated_usd: Decimal
    unresolved: int
    cost_complete: bool
    rejected: int
    model_calls: int
    rounds_completed: int
    duration_ms: int
    reason: Reason | None
    overrun: bool
    candidate_id: str | None


def money(value: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 150
        return value.quantize(Decimal("1e-12"), rounding=ROUND_CEILING)


def quote(rates: Rates, inputs: int, outputs: int) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 150
        return money(
            (Decimal(str(rates.input_usd)) * inputs + Decimal(str(rates.output_usd)) * outputs)
            / 1000000
        )


class Ledger:
    def __init__(self, policy: Budget, run_id: UUID, start: float, emit: Callable):
        self.policy = policy
        self.run_id = run_id
        self.start = start
        self.emit = emit
        self.end = None if policy.deadline_ms is None else start + policy.deadline_ms / 1000
        self.gate = (
            asyncio.Semaphore(policy.max_concurrent_calls) if policy.max_concurrent_calls else None
        )
        self.pending: dict[UUID, Reservation] = {}
        self.dispatched: set[UUID] = set()
        self.seen: set[UUID] = set()
        self.active = self.consumed = self.uncertain = self.released = Amount()
        self.billed = self.estimated = Decimal(0)
        self.calls = self.rounds = self.completed = self.rejected = self.unresolved = 0
        self.cost_complete = True
        self.overrun = False
        self.reason: Reason | None = None
        self.candidate_id: str | None = None
        self.history: list[Message] = []
        self.event("budget.initialized")

    def remaining(self) -> float | None:
        return None if self.end is None else max(0.0, self.end - time.monotonic())

    def check(self) -> None:
        if self.remaining() == 0:
            self.reject("deadline")
        if self.reason:
            raise Exhausted(self.reason)

    def event(self, kind: str, r: Reservation | None = None, **fields) -> None:
        left = self.remaining()
        if r:
            fields.update(
                reservation_id=r.reservation_id, attempt_id=r.attempt_id, reserved=r.reserved
            )
            fields["rates_version"] = r.rates.version if r.rates else None
            fields.setdefault("pricing", "configured" if r.rates else "unknown")
        self.emit(
            kind,
            ResourceEvent(
                remaining_ms=None if left is None else int(left * 1000),
                available=self.balance(),
                **fields,
            ),
        )

    def reject(self, reason: Reason, ref: Reference | None = None) -> NoReturn:
        if self.reason is None or (reason == "deadline" and self.reason != "deadline"):
            self.reason = reason
            self.rejected += 1
            kind = {"context": "context.rejected", "deadline": "deadline.exceeded"}.get(
                reason, "budget.rejected"
            )
            self.event(kind, reason=reason, attempt_id=ref.attempt_id if ref else None)
        raise Exhausted(self.reason)

    def balance(self) -> Balance:
        used = self.consumed.plus(self.uncertain).plus(self.active)

        def left(key: str):
            cap = getattr(self.policy, "max_" + key)
            n = {"model_calls": self.calls, "rounds": self.rounds}.get(
                key, getattr(used, key, None)
            )
            return None if cap is None else max(0, cap - n)

        return Balance(**{name: left(name) for name in Balance.model_fields})

    def begin(self, round_start: bool = False) -> None:
        self.check()
        if round_start:
            if self.rounds == self.policy.max_rounds:
                self.reject("rounds")
            self.rounds += 1
        else:
            if self.calls == self.policy.max_model_calls:
                self.reject("model_calls")
            self.calls += 1

    async def acquire(self) -> None:
        self.check()
        if self.gate:
            wait = self.policy.queue_timeout_ms
            if wait is None or not self.gate.locked():
                await self.gate.acquire()
            else:
                try:
                    await asyncio.wait_for(self.gate.acquire(), wait / 1000)
                except asyncio.TimeoutError:
                    self.reject("concurrency")

    def check_retry(self, ref: Reference, delay: float) -> None:
        self.check()
        available = self.balance()
        hold = 0 if ref.phase == "synthesis" else self.policy.synthesis_attempts
        if available.provider_attempts is not None and available.provider_attempts <= hold:
            self.reject("provider_attempts", ref)
        if available.output_tokens == 0:
            self.reject("output_tokens", ref)
        if available.total_tokens == 0:
            self.reject("total_tokens", ref)
        left = self.remaining()
        if left is not None and delay >= left:
            self.reject("deadline", ref)

    def reserve(
        self, ref: Reference, provider: BaseProvider, messages: list[Message]
    ) -> tuple[Reservation, list[Message]]:
        self.check()
        if ref.run_id != self.run_id or ref.attempt_id in self.seen:
            raise ValueError("Invalid attempt owner or duplicate attempt")
        p = self.policy
        cfg = provider.config
        if cfg.rates is None and p.max_cost_usd is not None:
            self.reject("unknown_price", ref)
        outputs = cfg.max_tokens
        if type(outputs) is not int or not 1 <= outputs <= 10**12:
            self.reject("output_tokens", ref)
        windows = [w for w in (p.context_window, cfg.context_window) if w is not None]
        prepared = list(messages)
        while True:
            self.check()
            inputs = provider.estimate_input(prepared)
            if type(inputs) is not int or not 0 <= inputs <= 10**12:
                self.reject("context", ref)
            if not windows or inputs + outputs <= min(windows):
                break
            if p.overflow == "reject" or not self.compact(prepared):
                self.reject("context", ref)
        if len(prepared) != len(messages):
            self.event(
                "context.compacted",
                attempt_id=ref.attempt_id,
                removed=len(messages) - len(prepared),
            )
        amount = Amount(
            input_tokens=inputs,
            output_tokens=outputs,
            provider_attempts=1,
            cost_usd=quote(cfg.rates, inputs, outputs) if cfg.rates else Decimal(0),
        )
        available = self.balance()
        dimensions: tuple[Reason, ...] = (
            "provider_attempts",
            "input_tokens",
            "output_tokens",
            "total_tokens",
            "cost_usd",
        )
        for key in dimensions:
            limit = getattr(available, key)
            if limit is None:
                continue
            if ref.phase != "synthesis":
                if key == "cost_usd":
                    limit -= p.synthesis_cost_usd
                if key == "provider_attempts":
                    limit -= p.synthesis_attempts
            if getattr(amount, key) > limit:
                self.reject(key, ref)
        self.check()
        r = Reservation(
            run_id=self.run_id, attempt_id=ref.attempt_id, reserved=amount, rates=cfg.rates
        )
        self.pending[r.reservation_id] = r
        self.seen.add(ref.attempt_id)
        self.active = self.active.plus(amount)
        self.event("budget.reserved", r)
        return r, prepared

    def compact(self, messages: list[Message]) -> bool:
        # Identity prevents equal user text or judge data from becoming eligible.
        eligible = {id(m) for m in self.history}
        for i, m in enumerate(messages[:-1]):
            if (
                id(m) in eligible
                and m.role == "user"
                and id(messages[i + 1]) in eligible
                and messages[i + 1].role == "assistant"
            ):
                del messages[i : i + 2]
                return True
        if self.policy.overflow == "compact":
            seen: set[tuple[str, str | None]] = set()
            duplicate = None
            for i in range(len(messages) - 1, -1, -1):
                m = messages[i]
                if m.role == "assistant" and id(m) not in eligible:
                    key = (m.content, m.name)
                    if key in seen:
                        duplicate = i
                    seen.add(key)
            if duplicate is not None:
                del messages[duplicate]
                return True
        return False

    def validate(self, r: Reservation, sent: bool) -> None:
        if (
            self.pending.get(r.reservation_id) is not r
            or (r.reservation_id in self.dispatched) != sent
        ):
            raise ValueError("Invalid reservation transition")

    def dispatch(self, r: Reservation) -> None:
        self.validate(r, False)
        if self.remaining() == 0:
            self.reject("deadline")
        self.dispatched.add(r.reservation_id)
        self.event("budget.dispatched", r)

    def settle(self, r: Reservation, usage: TokenUsage | None) -> None:
        self.validate(r, True)
        self.dispatched.remove(r.reservation_id)
        del self.pending[r.reservation_id]
        cap = r.reserved
        self.active = self.active.plus(cap, -1)
        exact = bool(
            usage
            and usage.source == "reported"
            and usage.total_tokens == usage.prompt_tokens + usage.completion_tokens
        )
        billed = usage.billed_usd if usage else None
        known = billed is not None or (exact and r.rates is not None)
        price = Decimal(0)
        pricing = "unknown"
        with localcontext() as ctx:
            ctx.prec = 150
            if billed is not None:
                price = money(Decimal(str(billed)))
                self.billed += price
                pricing = "billed"
            elif usage and r.rates and exact:
                price = quote(r.rates, usage.prompt_tokens, usage.completion_tokens)
                pricing = "configured"
            elif usage and (usage.estimated_cost_usd or r.rates):
                self.estimated += (
                    quote(r.rates, usage.prompt_tokens, usage.completion_tokens)
                    if r.rates
                    else money(Decimal(str(usage.estimated_cost_usd)))
                )
                pricing = "estimated"
        actual = Amount(
            input_tokens=usage.prompt_tokens if usage and exact else 0,
            output_tokens=usage.completion_tokens if usage and exact else 0,
            provider_attempts=1,
            cost_usd=price,
        )
        held = Amount(
            input_tokens=0 if exact else cap.input_tokens,
            output_tokens=0 if exact else cap.output_tokens,
            cost_usd=Decimal(0) if known else cap.cost_usd,
        )
        self.consumed = self.consumed.plus(actual)
        self.uncertain = self.uncertain.plus(held)
        self.cost_complete &= known
        uncertain = not exact or not known
        self.unresolved += int(uncertain)
        delta = cap.plus(actual, -1).plus(held, -1)
        self.released = self.released.plus(
            Amount(**{k: max(0, v) for k, v in delta.model_dump().items()})
        )
        self.event(
            "budget.uncertain" if uncertain else "budget.reconciled",
            r,
            consumed=actual,
            pricing=pricing,
        )
        if delta.input_tokens < 0 or delta.output_tokens < 0 or (r.rates and delta.cost_usd < 0):
            self.overrun = True
            self.event("budget.overrun", r, consumed=actual, pricing=pricing)
            used = self.consumed.plus(self.uncertain).plus(self.active)
            dimensions: tuple[Reason, ...] = (
                "cost_usd",
                "input_tokens",
                "output_tokens",
                "total_tokens",
            )
            for key in dimensions:
                limit = getattr(self.policy, "max_" + key)
                if limit is not None and getattr(used, key) > limit:
                    self.reason = self.reason or key
                    break

    def release(self, r: Reservation) -> None:
        self.validate(r, False)
        del self.pending[r.reservation_id]
        self.active = self.active.plus(r.reserved, -1)
        self.released = self.released.plus(r.reserved)
        self.event("budget.released", r)

    def snapshot(self) -> BudgetSummary:
        return BudgetSummary(
            policy=self.policy,
            consumed=self.consumed,
            uncertain=self.uncertain,
            active=self.active,
            released=self.released,
            available=self.balance(),
            billed_usd=self.billed,
            estimated_usd=self.estimated,
            unresolved=self.unresolved,
            cost_complete=self.cost_complete,
            rejected=self.rejected,
            model_calls=self.calls,
            rounds_completed=self.completed,
            duration_ms=int((time.monotonic() - self.start) * 1000),
            reason=self.reason,
            overrun=self.overrun,
            candidate_id=self.candidate_id,
        )
