"""Orchestrator — runs the multi-round council deliberation."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from copy import copy
from dataclasses import dataclass, field
from enum import Enum
from uuid import UUID

from .consensus import check_consensus
from .counselor import Counselor
from .execution import EngineName, Journal, Record, Round, Settings, State
from .memory import ConversationMemory
from .middleware import MiddlewareStack
from .models import TurnRecord
from .providers.base import Message
from .synthesis import (
    SYNTHESIS_PROMPT,
    ConsensusChecker,
    RankedSynthesizer,
    SingleSynthesizer,
    SynthesisEngine,
    VotingSynthesizer,
)
from .usage import CounselorUsage

logger = logging.getLogger("council")

# Re-export TurnRecord for backward compatibility
__all__ = [
    "SYNTHESIS_PROMPT",
    "DeliberationResult",
    "Orchestrator",
    "SynthesisStrategy",
    "TurnRecord",
]


class SynthesisStrategy(str, Enum):
    """How the final answer is produced after deliberation."""

    LAST_ROUND = "last-round"
    DESIGNATED = "designated"
    ROTATING = "rotating"


@dataclass
class DeliberationResult:
    """Full result of a council deliberation."""

    query: str
    turns: list[TurnRecord] = field(default_factory=list)
    final_response: str = ""
    rounds_completed: int = 0
    usage: list[CounselorUsage] = field(default_factory=list)
    total_cost_usd: float = 0.0
    execution: Record | None = field(default=None, compare=False, repr=False)

    @property
    def transcript(self) -> str:
        lines = [f"╭─ Query: {self.query}", "│"]
        current_round = 0
        for t in self.turns:
            if t.round != current_round:
                current_round = t.round
                lines.append(f"├─── Round {current_round} ───")
            lines.append(f"│ [{t.counselor_name} · {t.model}]")
            for line in t.content.strip().split("\n"):
                lines.append(f"│   {line}")
            lines.append("│")
        lines.append("├─── Final Response ───")
        for line in self.final_response.strip().split("\n"):
            lines.append(f"│ {line}")
        lines.append("╰──────────────────────")
        return "\n".join(lines)


class Orchestrator:
    """Manages the council deliberation process."""

    def __init__(
        self,
        counselors: list[Counselor],
        rounds: int = 2,
        until_consensus: bool = False,
        max_rounds: int = 50,
        synthesis: SynthesisStrategy = SynthesisStrategy.LAST_ROUND,
        synthesizer_index: int = 0,
        parallel_within_round: bool = False,
        memory: ConversationMemory | None = None,
        middleware: MiddlewareStack | None = None,
        synthesis_engine: SynthesisEngine | None = None,
    ) -> None:
        if not counselors:
            raise ValueError("Council needs at least one counselor.")
        if not until_consensus and rounds < 1:
            raise ValueError("Need at least 1 round of deliberation.")
        if until_consensus and max_rounds < 1:
            raise ValueError("max_rounds must be at least 1 in until-consensus mode.")

        self.counselors = counselors
        self.rounds = rounds
        self.until_consensus = until_consensus
        self.max_rounds = max_rounds
        self.synthesis = synthesis
        self.synthesizer_index = synthesizer_index
        self.parallel_within_round = parallel_within_round
        self.memory = memory
        self.middleware = middleware
        self.synthesis_engine = synthesis_engine or SingleSynthesizer(
            synthesizer_index=synthesizer_index
        )

        if middleware:
            for counselor in self.counselors:
                counselor.middleware = middleware

    def prepare(self, query: str, *, request_id: UUID | None = None) -> Run:
        return Run(self, query, request_id)

    async def deliberate(self, query: str) -> DeliberationResult:
        return await self.prepare(query).collect()

    def deliberate_stream(self, query: str) -> AsyncGenerator[TurnRecord | str, None]:
        return self.prepare(query).stream()


@dataclass(frozen=True)
class Proposal:
    member: Counselor
    text: str


class Run:
    """One invocation. Keep the handle to inspect failed or cancelled executions."""

    def __init__(self, owner: Orchestrator, query: str, request_id: UUID | None):
        self.memory = owner.memory
        self.middleware = owner.middleware
        self.engine = copy(owner.synthesis_engine)
        engines: dict[type[SynthesisEngine], EngineName] = {
            SingleSynthesizer: "single",
            VotingSynthesizer: "voting",
            RankedSynthesizer: "ranked",
            ConsensusChecker: "consensus",
        }
        self.settings = Settings(
            rounds=owner.rounds,
            until_consensus=owner.until_consensus,
            max_rounds=owner.max_rounds,
            parallel=owner.parallel_within_round,
            counselors=len(owner.counselors),
            judge_index=owner.synthesizer_index,
            strategy=owner.synthesis.value
            if isinstance(owner.synthesis, SynthesisStrategy)
            else owner.synthesis,
            engine=engines.get(type(self.engine), "custom"),
        )
        self._journal = Journal(
            self.settings, request_id, self.memory.session_id if self.memory else None
        )
        self.counselors = [c.scoped(self._journal, i) for i, c in enumerate(owner.counselors)]
        self.result = DeliberationResult(query=query)

    @property
    def record(self) -> Record | None:
        return self._journal.record

    @property
    def state(self) -> State:
        return self._journal.state

    def schedule(self) -> asyncio.Task[DeliberationResult]:
        """Schedule collection and account for cancellation before the first loop tick."""
        task = asyncio.create_task(self.collect())

        def on_done(done: asyncio.Task[DeliberationResult]) -> None:
            if done.cancelled() and self.state == State.PENDING:
                self.cancel_pending()

        task.add_done_callback(on_done)
        return task

    def cancel_pending(self) -> None:
        if self._journal.state != State.PENDING:
            raise ValueError("Only pending runs can be cancelled before dispatch")
        self._journal.transition(State.CANCELLED)
        self.result.execution = self.record

    async def collect(self) -> DeliberationResult:
        async for _ in self.stream():
            pass
        return self.result

    def _aggregate_usage(self) -> tuple[list[CounselorUsage], float]:
        usage_list: list[CounselorUsage] = []
        total_cost = 0.0
        for counselor in self.counselors:
            u = counselor.get_usage()
            if u and (u.total_tokens > 0 or u.estimated_cost_usd > 0):
                usage_list.append(
                    CounselorUsage(
                        counselor_name=counselor.name,
                        model=counselor.provider.model_name,
                        usage=u,
                    )
                )
                total_cost += u.estimated_cost_usd
        return usage_list, total_cost

    async def _propose(self, member: Counselor, discussion: list[Message]) -> Proposal:
        try:
            return Proposal(member, await member.respond(discussion))
        except Exception:  # noqa: BLE001 - preserve SDK-specific proposal failure handling
            # Legacy placeholder remains part of the transcript until item 04.
            return Proposal(member, f"[{member.name} was unable to respond this round.]")

    async def _round(self, discussion: list[Message]) -> list[Proposal]:
        if self.settings.parallel:
            tasks = [
                asyncio.create_task(self._propose(c, list(discussion))) for c in self.counselors
            ]
            try:
                return list(await asyncio.gather(*tasks))
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        proposals = []
        current = list(discussion)
        for member in self.counselors:
            proposal = await self._propose(member, current)
            proposals.append(proposal)
            current.append(Message(role="assistant", content=f"[{member.name}]: {proposal.text}"))
        return proposals

    async def stream(self) -> AsyncGenerator[TurnRecord | str, None]:
        journal = self._journal
        if journal.state == State.CANCELLED:
            raise asyncio.CancelledError
        if journal.state != State.PENDING:
            raise ValueError("Run already consumed")
        result = self.result
        cfg = self.settings
        try:
            journal.transition(State.EXECUTING)
            if self.memory:
                journal.revision = self.memory.revision
                journal.history = tuple((m.role, m.content) for m in self.memory.get_context())
            discussion = [Message(role=r, content=t) for r, t in journal.history]
            discussion.append(Message(role="user", content=result.query))
            if self.middleware:
                await self.middleware.before_deliberation(result.query, self.counselors)
            limit = cfg.max_rounds if cfg.until_consensus else cfg.rounds
            for number in range(1, limit + 1):
                journal.transition(State.DELIBERATING)
                stage = Round(number=number)
                journal.emit("deliberation.round.started", stage)
                proposals = await self._round(discussion)
                for proposal in proposals:
                    c = proposal.member
                    turn = TurnRecord(
                        counselor_name=c.name,
                        model=c.provider.model_name,
                        round=number,
                        content=proposal.text,
                    )
                    result.turns.append(turn)
                    discussion.append(
                        Message(role="assistant", content=f"[{c.name}]: {proposal.text}")
                    )
                    yield turn
                result.rounds_completed = number
                agreed = False
                if cfg.until_consensus:
                    judge = self.counselors[cfg.judge_index % len(self.counselors)]
                    agreed, _, verdict = await check_consensus(judge, discussion, number)
                    result.turns.append(verdict)
                    yield verdict
                    if number == limit and not agreed:
                        logger.warning(
                            "Reached max_rounds (%d) without consensus; proceeding to synthesis.",
                            limit,
                        )
                journal.emit("deliberation.round.completed", stage)
                if agreed:
                    break
            journal.transition(State.SYNTHESIZING)
            journal.emit("synthesis.started")
            final, extra = await self.engine.synthesize(self.counselors, discussion, result.turns)
            if not isinstance(final, str):
                raise TypeError("Invalid synthesis result")
            journal.emit("synthesis.completed")
            for turn in extra:
                result.turns.append(turn)
                yield turn
            result.final_response = final
            result.usage, result.total_cost_usd = self._aggregate_usage()
            if self.middleware:
                await self.middleware.after_deliberation(result.query, result)
            if self.memory and journal.revision is not None:
                self.memory.commit(journal.revision, result.query, final)
            partial = any(o.status == "failed" for o in journal.outcomes)
            journal.transition(State.PARTIALLY_COMPLETED if partial else State.COMPLETED)
        except (asyncio.CancelledError, GeneratorExit):
            journal.transition(State.CANCELLED)
            raise
        except BaseException:
            journal.transition(State.FAILED)
            raise
        finally:
            result.execution = journal.record
        yield final
