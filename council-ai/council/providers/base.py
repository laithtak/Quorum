"""Base provider interface for LLM backends."""

from __future__ import annotations

import abc
import math
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import httpx

from ..usage import TokenUsage, usage_from_openai_response
from .circuit import Circuit
from .contracts import BreakerPolicy, InvalidResponse, Rates


@dataclass
class Message:
    """A single message in the conversation."""

    role: str  # "system" | "user" | "assistant"
    content: str
    name: str | None = None  # counselor name for display


@dataclass
class ProviderConfig:
    """Configuration for an LLM provider."""

    provider: str  # "openai" | "anthropic" | "google" | "ollama" | "openrouter"
    model: str
    api_key: str | None = field(default=None, repr=False)
    base_url: str | None = field(default=None, repr=False)  # for Ollama or custom endpoints
    temperature: float = 0.7
    max_tokens: int = 1024
    extra: dict = field(default_factory=dict, repr=False)
    connect_timeout: float = 10.0
    request_timeout: float = 120.0
    rates: Rates | None = None
    breaker: BreakerPolicy | None = None
    context_window: int | None = None

    def __post_init__(self) -> None:
        if self.context_window is not None and (
            type(self.context_window) is not int or not 0 <= self.context_window <= 10**12
        ):
            raise ValueError("Invalid context window")
        if not all(
            math.isfinite(n) and n > 0 for n in (self.connect_timeout, self.request_timeout)
        ):
            raise ValueError("Timeouts must be positive and finite")

    def timeout(self) -> httpx.Timeout:
        return httpx.Timeout(self.request_timeout, connect=self.connect_timeout)


@dataclass
class CompletionResult:
    """Result of a provider completion call."""

    text: str
    usage: TokenUsage | None = None
    cached: bool = False
    fallback: bool = False
    origin: UUID | None = None


def openai_result(model: str, response) -> CompletionResult:
    usage = usage_from_openai_response(model, getattr(response, "usage", None))
    choices = getattr(response, "choices", None)
    if not choices:
        raise InvalidResponse(usage)
    choice = choices[0]
    message = getattr(choice, "message", None)
    if getattr(choice, "finish_reason", None) == "content_filter" or isinstance(
        getattr(message, "refusal", None), str
    ):
        raise InvalidResponse(usage, refused=True)
    text = getattr(message, "content", None)
    if not isinstance(text, str):
        raise InvalidResponse(usage)
    return CompletionResult(text, usage)


class BaseProvider(abc.ABC):
    """Abstract base class for LLM providers."""

    def __init__(self, config: ProviderConfig) -> None:
        self.config = config
        self.scope = uuid4().hex
        self.circuit = Circuit(config.breaker) if config.breaker else None

    def estimate_input(self, messages: list[Message]) -> int:
        """Override for a local model tokenizer with full request framing."""
        return 32 + sum(
            16 + len(m.role.encode()) + len(m.content.encode()) + len((m.name or "").encode())
            for m in messages
        )

    @abc.abstractmethod
    async def complete(self, messages: list[Message]) -> CompletionResult:
        """Send messages and return the assistant response."""
        ...

    @property
    def model_name(self) -> str:
        return self.config.model

    @property
    def provider_name(self) -> str:
        return self.config.provider

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} model={self.config.model}>"
