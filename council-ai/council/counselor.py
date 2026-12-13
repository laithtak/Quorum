"""Counselor — an AI model with a deliberation persona."""

from __future__ import annotations

import asyncio
from copy import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .execution import Journal
from .middleware.cache_mw import cache_scope
from .providers.base import BaseProvider, CompletionResult, Message
from .usage import TokenUsage

if TYPE_CHECKING:
    from .middleware import MiddlewareStack


DEFAULT_PERSONA = (
    "You are a thoughtful counselor in a deliberation panel. "
    "You will see what other counselors have said. "
    "Engage critically: agree where warranted, challenge weak reasoning, "
    "add perspectives others missed, and refine the group's thinking. "
    "Be concise and substantive — no filler."
)


@dataclass
class Counselor:
    """A single counselor in the council."""

    name: str
    provider: BaseProvider
    persona: str = DEFAULT_PERSONA
    _history: list[Message] = field(default_factory=list, repr=False)
    _usage: TokenUsage = field(default_factory=TokenUsage, repr=False)
    middleware: MiddlewareStack | None = field(default=None, repr=False)

    _journal: Journal | None = field(default=None, init=False, repr=False)
    _slot: int = field(default=0, init=False, repr=False)

    def scoped(self, journal: Journal, slot: int) -> Counselor:
        member = copy(self)
        member._history = []
        member.reset_usage()
        member._journal = journal
        member._slot = slot
        return member

    @property
    def label(self) -> str:
        return f"{self.name} ({self.provider.model_name})"

    async def respond(self, discussion: list[Message]) -> str:
        """Generate this counselor's response given the discussion so far."""
        journal = self._journal
        call = journal.begin(self._slot) if journal else None
        scope = cache_scope.set(str(journal.session_id) if journal and journal.session_id else "")
        try:
            result = await self._complete_response(discussion)
            if (
                not isinstance(result, CompletionResult)
                or not isinstance(result.text, str)
                or (result.usage is not None and not isinstance(result.usage, TokenUsage))
            ):
                raise ValueError("Invalid provider completion")
            if result.usage is not None and not result.cached:
                self._usage = self._usage + result.usage
        except BaseException as error:
            if journal and call:
                journal.finish(
                    call, "cancelled" if isinstance(error, asyncio.CancelledError) else "failed"
                )
            raise
        finally:
            cache_scope.reset(scope)
        if journal and call:
            journal.finish(
                call,
                "cached" if result.cached else "unknown",
                None if result.cached else result.usage,
            )
        else:
            self._history.append(Message(role="assistant", content=result.text, name=self.name))
        return result.text

    async def _complete_response(self, discussion: list[Message]) -> CompletionResult:
        messages = [
            Message(role="system", content=self._build_system_prompt()),
            *discussion,
        ]

        async def _complete() -> CompletionResult:
            return await self.provider.complete(messages)

        if self.middleware:
            result = await self.middleware.run_complete(
                _complete,
                counselor_name=self.name,
                model=self.provider.model_name,
                provider_name=self.provider.provider_name,
                messages=messages,
            )
        else:
            result = await _complete()

        return result

    def get_usage(self) -> TokenUsage | None:
        if self._usage.total_tokens == 0 and self._usage.estimated_cost_usd == 0:
            return self._usage if self._usage.prompt_tokens else None
        return self._usage

    def reset_usage(self) -> None:
        self._usage = TokenUsage()

    def _build_system_prompt(self) -> str:
        return (
            f"Your name in this council is **{self.name}**.\n\n"
            f"{self.persona}\n\n"
            "When you respond, focus on the substance. "
            "Do not repeat what others said unless you're building on it."
        )
