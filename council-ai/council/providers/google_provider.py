"""Google Gemini provider."""

from __future__ import annotations

from google import genai
from google.genai import types

from ..usage import TokenUsage
from .base import BaseProvider, CompletionResult, Message, ProviderConfig
from .contracts import InvalidResponse


class GoogleProvider(BaseProvider):
    """Provider for Google Gemini models."""

    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(config)
        if not hasattr(types, "HttpRetryOptions"):
            raise ValueError("Gemini SDK must support explicit retry control")
        self._client = genai.Client(
            api_key=config.api_key,
            http_options=types.HttpOptions(
                retry_options=types.HttpRetryOptions(attempts=1),
                async_client_args={"timeout": config.timeout()},
            ),
        )

    async def complete(self, messages: list[Message]) -> CompletionResult:
        system_text = ""
        contents = []
        for m in messages:
            if m.role == "system":
                system_text += m.content + "\n"
            else:
                role = "user" if m.role == "user" else "model"
                contents.append(types.Content(role=role, parts=[types.Part(text=m.content)]))

        config = types.GenerateContentConfig(
            temperature=self.config.temperature,
            max_output_tokens=self.config.max_tokens,
        )
        if system_text.strip():
            config.system_instruction = system_text.strip()

        resp = await self._client.aio.models.generate_content(
            model=self.config.model,
            contents=contents,
            config=config,
        )

        usage = None
        if (
            resp.usage_metadata
            and resp.usage_metadata.prompt_token_count is not None
            and resp.usage_metadata.candidates_token_count is not None
        ):
            prompt = resp.usage_metadata.prompt_token_count or 0
            completion = resp.usage_metadata.candidates_token_count or 0
            usage = TokenUsage(
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_tokens=getattr(resp.usage_metadata, "total_token_count", None)
                or prompt + completion,
                model=self.config.model,
            )
        candidates = getattr(resp, "candidates", None)
        if (
            candidates
            and str(candidates[0].finish_reason).split(".")[-1]
            in {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT"}
        ) or getattr(getattr(resp, "prompt_feedback", None), "block_reason", None):
            raise InvalidResponse(usage, refused=True)
        return CompletionResult(text=resp.text or "", usage=usage)
