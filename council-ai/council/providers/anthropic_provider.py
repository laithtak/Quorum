"""Anthropic provider for Claude models."""

from __future__ import annotations

from anthropic import AsyncAnthropic, Timeout

from ..usage import TokenUsage
from .base import BaseProvider, CompletionResult, Message, ProviderConfig
from .contracts import InvalidResponse


class AnthropicProvider(BaseProvider):
    """Provider for Anthropic Claude models."""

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
        self._client = AsyncAnthropic(**kwargs)

    async def complete(self, messages: list[Message]) -> CompletionResult:
        system_text = ""
        chat_messages = []
        for m in messages:
            if m.role == "system":
                system_text += m.content + "\n"
            else:
                chat_messages.append({"role": m.role, "content": m.content})

        if not chat_messages or chat_messages[0]["role"] != "user":
            chat_messages.insert(0, {"role": "user", "content": "Begin."})

        merged: list[dict] = []
        for msg in chat_messages:
            if merged and merged[-1]["role"] == msg["role"]:
                merged[-1]["content"] += "\n\n" + msg["content"]
            else:
                merged.append(msg)

        kwargs: dict = {
            "model": self.config.model,
            "messages": merged,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
        }
        if system_text.strip():
            kwargs["system"] = system_text.strip()

        resp = await self._client.messages.create(**kwargs)

        usage = None
        if resp.usage:
            prompt = resp.usage.input_tokens
            completion = resp.usage.output_tokens
            usage = TokenUsage(
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_tokens=prompt + completion,
                model=self.config.model,
            )
        if getattr(resp, "stop_reason", None) == "refusal":
            raise InvalidResponse(usage, refused=True)
        if not resp.content:
            raise InvalidResponse(usage)
        text = getattr(resp.content[0], "text", None)
        if not isinstance(text, str):
            raise InvalidResponse(usage)
        return CompletionResult(text=text, usage=usage)
