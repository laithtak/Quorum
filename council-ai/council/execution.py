"""Credential-free execution records and the single-writer run journal."""

from __future__ import annotations

import time
from collections import deque
from datetime import datetime, timezone
from enum import Enum
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .agreement import Policy, Summary
from .providers.contracts import Attempt, Reference
from .resources import BudgetSummary, Ledger, ResourceEvent
from .usage import TokenUsage


class State(str, Enum):
    PENDING = "pending"
    ROUTING = "routing"
    EXECUTING = "executing"
    DELIBERATING = "deliberating"
    SYNTHESIZING = "synthesizing"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    PARTIALLY_COMPLETED = "partially_completed"
    ABSTAINED = "abstained"
    BUDGET_EXHAUSTED = "budget_exhausted"
    FAILED = "failed"
    CANCELLED = "cancelled"


_NEXT = {
    State.PENDING: {State.EXECUTING},
    State.EXECUTING: {State.DELIBERATING},
    State.DELIBERATING: {State.DELIBERATING, State.SYNTHESIZING, State.ABSTAINED},
    State.SYNTHESIZING: {State.COMPLETED, State.PARTIALLY_COMPLETED},
}


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


EngineName = Literal["single", "voting", "ranked", "consensus", "custom"]


class Settings(Frozen):
    consensus_policy: Policy | None = None
    rounds: int
    until_consensus: bool
    max_rounds: int
    parallel: bool
    counselors: int
    engine: EngineName
    judge_index: int
    strategy: Literal["last-round", "designated", "rotating"]


class Round(Frozen):
    number: int


class ModelCall(Frozen):
    slot: int
    call: int


class Outcome(ModelCall):
    origin: UUID | None = None
    status: Literal["reported", "unknown", "cached", "failed", "cancelled"]
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    estimated_cost_usd: float | None = None


Kind = Literal[
    "budget.initialized",
    "budget.reserved",
    "budget.dispatched",
    "budget.released",
    "budget.reconciled",
    "budget.uncertain",
    "budget.rejected",
    "budget.overrun",
    "budget.exhausted",
    "deadline.exceeded",
    "context.compacted",
    "context.rejected",
    "provider.attempt.started",
    "provider.attempt.completed",
    "provider.attempt.failed",
    "provider.attempt.timed_out",
    "provider.attempt.cancelled",
    "provider.attempt.rejected",
    "provider.retry.scheduled",
    "provider.fallback.started",
    "provider.circuit.opened",
    "provider.circuit.half_open",
    "provider.circuit.closed",
    "usage.reconciled",
    "run.abstained",
    "run.started",
    "run.state.changed",
    "model.started",
    "model.completed",
    "model.failed",
    "model.cancelled",
    "deliberation.round.started",
    "deliberation.round.completed",
    "consensus.started",
    "consensus.assessed",
    "consensus.invalid",
    "consensus.disagreement_detected",
    "consensus.stopping_decision",
    "synthesis.started",
    "synthesis.completed",
    "run.completed",
    "run.failed",
    "run.cancelled",
]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


Payload = ResourceEvent | Outcome | ModelCall | Round | Summary | Attempt | Reference | None


class Event(Frozen):
    event_id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    sequence: int
    schema_version: Literal[1] = 1
    timestamp: datetime = Field(default_factory=utcnow)
    state: State
    type: Kind
    payload: Payload = None

    @model_validator(mode="after")
    def check_payload(self) -> Event:
        if self.type.startswith(("budget.", "deadline.", "context.")):
            valid = isinstance(self.payload, ResourceEvent)
        elif self.type.startswith("provider.") or self.type == "usage.reconciled":
            valid = isinstance(self.payload, Reference) and self.payload.run_id == self.run_id
            if (
                self.type == "usage.reconciled"
                or self.type.startswith("provider.attempt.")
                and self.type != "provider.attempt.started"
            ):
                valid = valid and isinstance(self.payload, Attempt)
        elif self.type == "model.started":
            valid = type(self.payload) is ModelCall
        elif self.type.startswith("model."):
            allowed = {
                "model.completed": {"reported", "cached", "unknown"},
                "model.failed": {"failed"},
                "model.cancelled": {"cancelled"},
            }
            valid = isinstance(self.payload, Outcome) and self.payload.status in allowed[self.type]
        elif self.type.startswith("consensus.") and self.type not in (
            "consensus.started",
            "consensus.invalid",
        ):
            valid = isinstance(self.payload, Summary) and self.payload.run_id == self.run_id
        elif self.type.startswith(("deliberation.", "consensus.")):
            valid = isinstance(self.payload, Round)
        else:
            valid = self.payload is None
        if not valid:
            raise ValueError("Payload does not match event type")
        return self


class Record(Frozen):
    run_id: UUID
    request_id: UUID
    session_id: UUID | None
    revision: int | None
    history_size: int
    settings: Settings
    state: State
    created_at: datetime
    completed_at: datetime | None
    started_monotonic: float
    sequence: int
    events: tuple[Event, ...]
    outcomes: tuple[Outcome, ...]
    assessments: tuple[Summary, ...] = ()
    budget: BudgetSummary | None = None
    attempts: tuple[Attempt, ...] = ()

    @property
    def cost_complete(self) -> bool:
        if self.budget:
            return self.budget.cost_complete
        return all(a.pricing != "unknown" for a in self.attempts)


class Journal:
    """All updates are synchronous on the owning loop, including parallel callbacks."""

    def __init__(self, settings: Settings, request_id: UUID | None, session_id: UUID | None):
        if any(
            value is not None and not isinstance(value, UUID) for value in (request_id, session_id)
        ):
            raise TypeError("Expected UUID identifiers")
        self.run_id = uuid4()
        self.request_id = request_id or uuid4()
        self.session_id = session_id
        self.settings = settings
        self.created = utcnow()
        self.start = time.monotonic()
        self.state = State.PENDING
        self.sequence = 0
        self.events: deque[Event] = deque(maxlen=512)
        self.attempts: list[Attempt] = []
        self.assessments: list[Summary] = []
        self.outcomes: list[Outcome] = []
        self.history: tuple[tuple[str, str], ...] = ()
        self.revision: int | None = None
        self.record: Record | None = None
        self.ledger: Ledger | None = None
        self.emit("run.started")

    def emit(
        self,
        kind: Kind,
        payload: Payload = None,
    ) -> None:
        if self.record is not None or kind in {
            "budget.exhausted",
            "run.failed",
            "run.cancelled",
            "run.completed",
            "run.abstained",
        }:
            raise ValueError("Terminal events are owned by transition")
        self._append(kind, payload)

    def _append(
        self,
        kind: Kind,
        payload: Payload = None,
    ) -> None:
        event = Event(
            run_id=self.run_id,
            sequence=self.sequence + 1,
            state=self.state,
            type=kind,
            payload=payload,
        )
        self.sequence += 1
        self.events.append(event)

    def transition(self, target: State) -> None:
        allowed = _NEXT.get(self.state, set()) | {State.FAILED, State.CANCELLED}
        if self.ledger and self.ledger.reason:
            allowed.add(State.BUDGET_EXHAUSTED)
        if self.record is not None or target not in allowed:
            raise ValueError(f"Invalid transition {self.state} -> {target}")
        self.state = target
        if target in _NEXT:
            self.emit("run.state.changed")
            return
        kind: Kind = "run.completed"
        if target == State.FAILED:
            kind = "run.failed"
        elif target == State.CANCELLED:
            kind = "run.cancelled"
        elif target == State.ABSTAINED:
            kind = "run.abstained"
        if target == State.BUDGET_EXHAUSTED and self.ledger:
            self._append(
                "budget.exhausted",
                ResourceEvent(
                    reason=self.ledger.reason,
                    available=self.ledger.balance(),
                    remaining_ms=0 if self.ledger.reason == "deadline" else None,
                ),
            )
        else:
            self._append(kind)
        self.record = Record(
            run_id=self.run_id,
            request_id=self.request_id,
            session_id=self.session_id,
            revision=self.revision,
            history_size=len(self.history),
            budget=self.ledger.snapshot() if self.ledger else None,
            settings=self.settings,
            state=target,
            created_at=self.created,
            completed_at=utcnow(),
            started_monotonic=self.start,
            sequence=self.sequence,
            events=tuple(self.events),
            outcomes=tuple(self.outcomes),
            attempts=tuple(self.attempts),
            assessments=tuple(self.assessments),
        )
        if self.ledger:
            self.ledger.history = []
        self.history = ()

    def begin(self, slot: int) -> ModelCall:
        if self.ledger:
            self.ledger.begin()
        call = ModelCall(slot=slot, call=self.sequence + 1)
        self.emit("model.started", call)
        return call

    def finish(
        self,
        call: ModelCall,
        status: Literal["failed", "cancelled", "cached", "unknown"],
        usage: TokenUsage | None = None,
        origin: UUID | None = None,
    ) -> None:
        outcome = Outcome(
            origin=origin,
            slot=call.slot,
            call=call.call,
            status="reported" if usage is not None else status,
            prompt_tokens=usage.prompt_tokens if usage else None,
            completion_tokens=usage.completion_tokens if usage else None,
            total_tokens=usage.total_tokens if usage else None,
            estimated_cost_usd=next(
                (a.cost_usd for a in reversed(self.attempts) if a.attempt_id == origin), None
            )
            if usage
            else None,
        )
        kind: Kind = "model.completed"
        if status == "failed":
            kind = "model.failed"
        elif status == "cancelled":
            kind = "model.cancelled"
        self.emit(kind, outcome)
        self.outcomes.append(outcome)
