"""Counselor — an AI model with a deliberation persona."""

from __future__ import annotations

import asyncio
import hashlib
import json
from copy import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .execution import Journal
from .middleware.cache_mw import CacheMiddleware, cache_scope
from .middleware.retry_mw import RetryMiddleware
from .providers.base import BaseProvider, CompletionResult, Message
from .providers.contracts import Recovery
from .providers.runner import Dispatch, check_fallback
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

    recovery: Recovery | None = None
    fallback: BaseProvider | None = field(default=None, repr=False)
    last_fallback: bool = field(default=False, init=False, repr=False)
    _journal: Journal | None = field(default=None, init=False, repr=False)
    usage_by_model: dict[str, TokenUsage] = field(default_factory=dict, init=False, repr=False)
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

    def _charge(self, usage: TokenUsage) -> None:
        self._usage = self._usage + usage
        self.usage_by_model[usage.model] = (
            self.usage_by_model.get(usage.model, TokenUsage()) + usage
        )

    async def respond(self, discussion: list[Message], *, judge: bool = False) -> str:
        """Account at the transport boundary. Cache reads never invoke Dispatch."""
        journal = self._journal
        layers = self.middleware.middlewares if self.middleware else []
        legacy = [m.policy for m in layers if isinstance(m, RetryMiddleware)]
        if len(legacy) > 1 or (legacy and self.recovery):
            raise ValueError("Configure exactly one retry owner")
        policy = self.recovery or (legacy[0] if legacy else Recovery())
        check_fallback(self.provider, self.fallback, policy)
        call = journal.begin(self._slot) if journal else None
        dispatch = Dispatch(journal, call, policy, self._charge, judge=judge)
        dispatch.cached = any(isinstance(m, CacheMiddleware) for m in layers)
        messages = [Message(role="system", content=self._build_system_prompt()), *discussion]
        self.last_fallback = False

        async def complete() -> CompletionResult:
            return await dispatch.execute(self.provider, messages, self.fallback)

        scope = None
        try:
            if dispatch.cached:
                cfg = self.provider.config
                history = (
                    {id(m) for m in journal.ledger.history} if journal and journal.ledger else set()
                )
                key = json.dumps(
                    [
                        self.provider.scope,
                        str(journal.session_id) if journal else "",
                        cfg.provider,
                        cfg.base_url,
                        cfg.api_key,
                        cfg.temperature,
                        cfg.max_tokens,
                        cfg.extra,
                        cfg.context_window,
                        [id(m) in history for m in messages],
                        (journal.ledger.policy.context_window, journal.ledger.policy.overflow)
                        if journal and journal.ledger
                        else None,
                    ],
                    sort_keys=True,
                )
                scope = cache_scope.set(hashlib.sha256(key.encode()).hexdigest())
            result = (
                await self.middleware.run_complete(
                    complete,
                    counselor_name=self.name,
                    model=self.provider.model_name,
                    provider_name=self.provider.provider_name,
                    messages=messages,
                )
                if self.middleware
                else await complete()
            )
            if (
                result
                and isinstance(result, CompletionResult)
                and result.cached
                and journal
                and journal.ledger
            ):
                journal.ledger.check()
            if (
                not isinstance(result, CompletionResult)
                or not isinstance(result.text, str)
                or not result.text.strip()
            ):
                raise ValueError("Invalid completion middleware result")
        except BaseException as error:
            if journal and call:
                journal.finish(
                    call, "cancelled" if isinstance(error, asyncio.CancelledError) else "failed"
                )
            raise
        finally:
            if scope is not None:
                cache_scope.reset(scope)
        self.last_fallback = result.fallback
        if journal and call:
            journal.finish(
                call,
                "cached" if result.cached else "unknown",
                None if result.cached else result.usage,
                origin=result.origin,
            )
        else:
            self._history.append(Message(role="assistant", content=result.text, name=self.name))
        return result.text

    def get_usage(self) -> TokenUsage | None:
        if self._usage.total_tokens == 0 and self._usage.estimated_cost_usd == 0:
            return self._usage if self._usage.prompt_tokens else None
        return self._usage

    def reset_usage(self) -> None:
        self._usage = TokenUsage()
        self.usage_by_model = {}

    def _build_system_prompt(self) -> str:
        return (
            f"Your name in this council is **{self.name}**.\n\n"
            f"{self.persona}\n\n"
            "When you respond, focus on the substance. "
            "Do not repeat what others said unless you're building on it."
        )
