"""Synthesis engines — strategies for producing the final council response."""

from __future__ import annotations

import abc
from collections import Counter
from dataclasses import dataclass

from .agreement import Assessment, Decision
from .consensus import check_consensus
from .counselor import Counselor
from .models import TurnRecord
from .providers.base import Message
from .providers.contracts import ProviderError

SYNTHESIS_PROMPT = (
    "The council has finished deliberating. "
    "Synthesize the discussion into a single, clear, final response for the user. "
    "Incorporate the strongest points from all counselors. "
    "Preserve significant unresolved disagreements and minority views. Agreement is not proof. "
    "Do NOT mention the council, the deliberation process, or individual counselors — "
    "respond as if you are giving the user a direct answer."
)


class SynthesisEngine(abc.ABC):
    """Abstract synthesis strategy."""

    @abc.abstractmethod
    async def synthesize(
        self,
        counselors: list[Counselor],
        discussion: list[Message],
        turns: list[TurnRecord],
    ) -> tuple[str, list[TurnRecord]]:
        """Return final response and any extra turns from synthesis."""
        ...


@dataclass
class SingleSynthesizer(SynthesisEngine):
    """Designated counselor synthesizes the final answer (default)."""

    synthesizer_index: int = 0

    async def synthesize(
        self,
        counselors: list[Counselor],
        discussion: list[Message],
        turns: list[TurnRecord],
    ) -> tuple[str, list[TurnRecord]]:
        synthesizer = counselors[self.synthesizer_index % len(counselors)]
        synthesis_messages = list(discussion) + [Message(role="user", content=SYNTHESIS_PROMPT)]
        final = await synthesizer.respond(synthesis_messages)
        return final, []


@dataclass
class VotingSynthesizer(SynthesisEngine):
    """Counselors vote on last-round responses; majority wins."""

    synthesizer_index: int = 0

    async def synthesize(
        self,
        counselors: list[Counselor],
        discussion: list[Message],
        turns: list[TurnRecord],
    ) -> tuple[str, list[TurnRecord]]:
        if not turns:
            return "", []

        last_round = max(t.round for t in turns)
        candidates = [t for t in turns if t.round == last_round]
        if len(candidates) <= 1 or len({t.counselor_name.casefold() for t in candidates}) != len(
            candidates
        ):
            synth = SingleSynthesizer(self.synthesizer_index)
            return await synth.synthesize(counselors, discussion, turns)

        vote_prompt = (
            "The council has finished deliberating. Review the last-round responses "
            "and reply with ONLY the name of the counselor whose answer is strongest. "
            f"Candidates: {', '.join(t.counselor_name for t in candidates)}"
        )
        votes: list[str] = []
        extra_turns: list[TurnRecord] = []
        for counselor in counselors:
            try:
                response = await counselor.respond(
                    list(discussion) + [Message(role="user", content=vote_prompt)]
                )
            except ProviderError:
                continue
            extra_turns.append(
                TurnRecord(
                    counselor_name=counselor.name,
                    model=counselor.provider.model_name,
                    round=last_round + 1,
                    content=f"Vote: {response}",
                )
            )
            for c in candidates:
                if c.counselor_name.casefold() == response.strip().casefold():
                    votes.append(c.counselor_name)
                    break

        if votes:
            winner = Counter(votes).most_common(1)[0][0]
            for c in candidates:
                if c.counselor_name == winner:
                    return c.content, extra_turns

        synth = SingleSynthesizer(self.synthesizer_index)
        final, synth_extra = await synth.synthesize(counselors, discussion, turns)
        return final, extra_turns + synth_extra


@dataclass
class ConsensusChecker(SynthesisEngine):
    """Reuse the final round assessment without another judge or bonus round."""

    synthesizer_index: int = 0
    assessment: Assessment | None = None

    async def synthesize(
        self, counselors: list[Counselor], discussion: list[Message], turns: list[TurnRecord]
    ) -> tuple[str, list[TurnRecord]]:
        extra: list[TurnRecord] = []
        if self.assessment is None:
            judge = counselors[self.synthesizer_index % len(counselors)]
            agreed, _, turn = await check_consensus(
                judge, discussion, max((t.round for t in turns), default=1)
            )
            extra.append(turn)
        else:
            agreed = self.assessment.decision == Decision.AGREEMENT
        if agreed and turns:
            last = max(t.round for t in turns)
            return "\n\n".join(
                f"[{t.counselor_name}]: {t.content}" for t in turns if t.round == last
            ), extra
        answer, _ = await SingleSynthesizer(self.synthesizer_index).synthesize(
            counselors, discussion, turns
        )
        return answer, extra


@dataclass
class RankedSynthesizer(SynthesisEngine):
    """Borda-count ranking of last-round responses."""

    synthesizer_index: int = 0

    async def synthesize(
        self,
        counselors: list[Counselor],
        discussion: list[Message],
        turns: list[TurnRecord],
    ) -> tuple[str, list[TurnRecord]]:
        if not turns:
            return "", []

        last_round = max(t.round for t in turns)
        candidates = [t for t in turns if t.round == last_round]
        if len(candidates) <= 1 or len({t.counselor_name.casefold() for t in candidates}) != len(
            candidates
        ):
            synth = SingleSynthesizer(self.synthesizer_index)
            return await synth.synthesize(counselors, discussion, turns)

        names = [c.counselor_name for c in candidates]
        rank_prompt = (
            "Rank the following counselor responses from best to worst. "
            f"Reply with counselor names only, comma-separated: {', '.join(names)}"
        )
        scores: Counter[str] = Counter()
        extra_turns: list[TurnRecord] = []
        n = len(candidates)
        for counselor in counselors:
            try:
                response = await counselor.respond(
                    list(discussion) + [Message(role="user", content=rank_prompt)]
                )
            except ProviderError:
                continue
            extra_turns.append(
                TurnRecord(
                    counselor_name=counselor.name,
                    model=counselor.provider.model_name,
                    round=last_round + 1,
                    content=f"Ranking: {response}",
                )
            )
            ranked = [s.strip() for s in response.split(",")]
            if len(ranked) != n or sorted(ranked) != sorted(names) or len(set(names)) != n:
                continue
            for i, name in enumerate(ranked):
                for c in candidates:
                    if c.counselor_name == name:
                        scores[c.counselor_name] += n - i
                        break

        if scores:
            winner = scores.most_common(1)[0][0]
            for c in candidates:
                if c.counselor_name == winner:
                    return c.content, extra_turns

        synth = SingleSynthesizer(self.synthesizer_index)
        final, synth_extra = await synth.synthesize(counselors, discussion, turns)
        return final, extra_turns + synth_extra


def build_synthesis_engine(
    strategy: str,
    synthesizer_index: int = 0,
) -> SynthesisEngine:
    """Factory for synthesis engines from config string."""
    mapping: dict[
        str, type[SingleSynthesizer | VotingSynthesizer | ConsensusChecker | RankedSynthesizer]
    ] = {
        "single": SingleSynthesizer,
        "last-round": SingleSynthesizer,
        "designated": SingleSynthesizer,
        "voting": VotingSynthesizer,
        "consensus": ConsensusChecker,
        "ranked": RankedSynthesizer,
    }
    cls = mapping.get(strategy, SingleSynthesizer)
    return cls(synthesizer_index=synthesizer_index)
