"""Ollama provider for local open-source models.

Uses Ollama's OpenAI-compatible API, so any model pulled into Ollama works:
  ollama pull llama3.1
  ollama pull mistral
  ollama pull qwen2
"""

from __future__ import annotations

from typing import cast

from openai import AsyncOpenAI, Timeout
from openai.types.chat import ChatCompletionMessageParam

from .base import BaseProvider, CompletionResult, Message, ProviderConfig, openai_result

DEFAULT_OLLAMA_URL = "http://localhost:11434/v1"


class OllamaProvider(BaseProvider):
    """Provider for locally-running Ollama models."""

    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(config)
        base_url = config.base_url or DEFAULT_OLLAMA_URL
        self._client = AsyncOpenAI(
            base_url=base_url,
            api_key="ollama",
            max_retries=0,
            timeout=Timeout(config.request_timeout, connect=config.connect_timeout),
        )

    async def complete(self, messages: list[Message]) -> CompletionResult:
        formatted = [{"role": m.role, "content": m.content} for m in messages]
        resp = await self._client.chat.completions.create(
            model=self.config.model,
            messages=cast(list[ChatCompletionMessageParam], formatted),
            temperature=self.config.temperature,
            max_tokens=self.config.max_tokens,
        )
        return openai_result(self.config.model, resp)
