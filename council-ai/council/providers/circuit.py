"""One breaker per client instance. Admission and settlement never yield."""

from __future__ import annotations

import time
from collections.abc import Callable
from enum import Enum

from .contracts import TRANSIENT, BreakerPolicy, Category


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class Circuit:
    def __init__(self, policy: BreakerPolicy, clock: Callable[[], float] = time.monotonic):
        self.policy = policy
        self.clock = clock
        self.state = CircuitState.CLOSED
        self.failures = 0
        self.epoch = 0
        self.active = 0
        self.reopen_at = 0.0

    def _change(self, state: CircuitState) -> None:
        self.state = state
        self.epoch += 1
        self.failures = self.active = 0
        if state == CircuitState.OPEN:
            self.reopen_at = self.clock() + self.policy.recovery_seconds

    def admit(self) -> int | None:
        if self.state == CircuitState.OPEN:
            if self.clock() < self.reopen_at:
                return None
            self._change(CircuitState.HALF_OPEN)
        if self.state == CircuitState.HALF_OPEN:
            if self.active >= self.policy.probes:
                return None
            self.active += 1
        return self.epoch

    def settle(self, ticket: int, category: Category | None, *, cancelled: bool = False) -> None:
        if ticket != self.epoch:
            return
        probe = self.state == CircuitState.HALF_OPEN
        if probe:
            self.active -= 1
        if cancelled:
            return
        if category is None:
            self.failures = 0
            if probe and self.active == 0:
                self._change(CircuitState.CLOSED)
        elif category in TRANSIENT and category in self.policy.categories:
            self.failures += 1
            if probe or self.failures >= self.policy.threshold:
                self._change(CircuitState.OPEN)
