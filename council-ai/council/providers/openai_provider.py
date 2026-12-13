"""OpenAI provider — also works with any OpenAI-compatible API (vLLM, LiteLLM, Together, etc.)."""

from __future__ import annotations

from typing import cast

from openai import AsyncOpenAI, Timeout
from openai.types.chat import ChatCompletionMessageParam

from .base import BaseProvider, CompletionResult, Message, ProviderConfig, openai_result


class OpenAIProvider(BaseProvider):
    """Provider for OpenAI and OpenAI-compatible APIs."""

    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(config)
        kwargs: dict = {
            "max_retries": 0,
            "timeout": Timeout(config.request_timeout, connect=config.connect_timeout),
        }
        if config.api_key:
            kwargs["api_key"] = config.api_key
        if config.base_url:
            kwargs["base_url"] = config.base_url
        self._client = AsyncOpenAI(**kwargs)

    async def complete(self, messages: list[Message]) -> CompletionResult:
        formatted = [{"role": m.role, "content": m.content} for m in messages]
        resp = await self._client.chat.completions.create(
            model=self.config.model,
            messages=cast(list[ChatCompletionMessageParam], formatted),
            temperature=self.config.temperature,
            max_tokens=self.config.max_tokens,
        )
        return openai_result(self.config.model, resp)
