"""Provider-independent, serializable recovery contracts. Never keep raw SDK errors."""

from __future__ import annotations

import asyncio
import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from enum import Enum
from typing import Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field


class Category(str, Enum):
    AUTHENTICATION = "authentication"
    AUTHORIZATION = "authorization"
    INVALID_REQUEST = "invalid_request"
    CONFIGURATION = "invalid_configuration"
    RATE_LIMIT = "rate_limit"
    QUOTA = "quota_exhausted"
    CONNECTION = "connection"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    CONTEXT = "context_length"
    UNSUPPORTED = "unsupported"
    INVALID_RESPONSE = "invalid_response"
    REFUSAL = "refusal"
    UNKNOWN = "unknown"
    OPEN = "circuit_open"


TRANSIENT = frozenset(
    {Category.CONNECTION, Category.TIMEOUT, Category.UNAVAILABLE, Category.RATE_LIMIT}
)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Recovery(Contract):
    max_attempts: int = Field(default=1, ge=1, le=8, strict=True)
    attempt_timeout: float | None = Field(default=None, gt=0)
    initial_delay: float = Field(default=0.5, ge=0)
    multiplier: float = Field(default=2, ge=1, le=10)
    max_delay: float = Field(default=15, ge=0, le=300)
    jitter: float = Field(default=0.25, ge=0, le=1)
    retryable: frozenset[Category] = TRANSIENT

    def delay(self, number: int, after: float | None, random_fraction: float) -> float | None:
        if after is not None and after > self.max_delay:
            return None
        ceiling = min(self.max_delay, self.initial_delay * self.multiplier ** (number - 1))
        return max(after or 0, ceiling * (1 - self.jitter * random_fraction))


class BreakerPolicy(Contract):
    threshold: int = Field(default=3, ge=1)
    recovery_seconds: float = Field(default=30, gt=0)
    probes: int = Field(default=1, ge=1, le=16)
    categories: frozenset[Category] = TRANSIENT


class Rates(Contract):
    """Developer-supplied USD per million tokens."""

    version: int = Field(default=1, strict=True, ge=1, le=2**31 - 1)
    input_usd: float = Field(ge=0, le=1e100)
    output_usd: float = Field(ge=0, le=1e100)


class Reference(Contract):
    run_id: UUID
    call: int
    slot: int
    attempt_id: UUID
    number: int
    provider: str
    model: str
    fallback: bool
    phase: Literal["proposal", "judge", "synthesis"]


class Failure(Reference):
    category: Category
    retryable: bool
    retry_after: float | None = None
    original_type: str | None = None


class ProviderError(RuntimeError):
    def __init__(self, failure: Failure):
        self.failure = failure
        super().__init__(f"Provider failure ({failure.category.value})")


class TransientError(ProviderError):
    """A transient condition. Local policy still controls retries."""


class PermanentError(ProviderError):
    """No further dispatch for this logical call."""


class NoUsableProposals(RuntimeError):
    """The round did not return a single usable answer."""


class InvalidResponse(ValueError):
    """Invalid or filtered output, possibly with billable usage."""

    def __init__(self, usage=None, *, refused: bool = False):
        self.usage = usage
        self.refused = refused
        super().__init__("Invalid provider response")


class Attempt(Reference):
    started_at: datetime
    completed_at: datetime
    elapsed_seconds: float
    status: Literal["success", "failed", "cancelled", "timed_out", "rejected"]
    failure: Failure | None = None
    cache: Literal["miss", "disabled"]
    tokens: Literal["reported", "estimated", "unknown", "not_dispatched"] = "unknown"
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    pricing: Literal["unknown", "configured", "estimated", "billed", "not_dispatched"] = "unknown"
    currency: Literal["USD"] = "USD"
    cost_usd: float | None = None
    rates: Rates | None = None


_CODES = {
    "insufficient_quota": Category.QUOTA,
    "billing_hard_limit_reached": Category.QUOTA,
    "context_length_exceeded": Category.CONTEXT,
    "context_window_exceeded": Category.CONTEXT,
    "unsupported_parameter": Category.UNSUPPORTED,
    "unsupported_model": Category.UNSUPPORTED,
    "content_filter": Category.REFUSAL,
    "content_policy_violation": Category.REFUSAL,
    "invalid_api_key": Category.AUTHENTICATION,
}
_TYPES = {
    "AuthenticationError": Category.AUTHENTICATION,
    "PermissionDeniedError": Category.AUTHORIZATION,
    "RateLimitError": Category.RATE_LIMIT,
    "APIConnectionError": Category.CONNECTION,
    "APITimeoutError": Category.TIMEOUT,
    "BadRequestError": Category.INVALID_REQUEST,
    "InternalServerError": Category.UNAVAILABLE,
    "APIResponseValidationError": Category.INVALID_RESPONSE,
    "ServerError": Category.UNAVAILABLE,
}
_STATUS = {
    400: Category.INVALID_REQUEST,
    401: Category.AUTHENTICATION,
    403: Category.AUTHORIZATION,
    404: Category.CONFIGURATION,
    408: Category.TIMEOUT,
    413: Category.CONTEXT,
    422: Category.INVALID_REQUEST,
    429: Category.RATE_LIMIT,
    500: Category.UNAVAILABLE,
    502: Category.UNAVAILABLE,
    503: Category.UNAVAILABLE,
    504: Category.TIMEOUT,
    529: Category.UNAVAILABLE,
}


def retry_after(value: object) -> float | None:
    if not isinstance(value, (str, int, float)):
        return None
    try:
        seconds = float(value)
    except (ValueError, OverflowError):
        try:
            seconds = (
                parsedate_to_datetime(str(value)) - datetime.now(timezone.utc)
            ).total_seconds()
        except (ValueError, OverflowError, TypeError):
            return None
    return max(0, seconds) if math.isfinite(seconds) else None


def normalize(exc: Exception, ref: Reference) -> Failure:
    response = getattr(exc, "response", None)
    status = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
    code = getattr(exc, "code", None)
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        details = body.get("error", body)
        if isinstance(details, dict):
            code = details.get("code") or details.get("type") or code
    name = type(exc).__name__
    if isinstance(status, int) and status in (401, 403):
        category = _STATUS[status]
    elif isinstance(exc, InvalidResponse):
        category = Category.REFUSAL if exc.refused else Category.INVALID_RESPONSE
    elif isinstance(exc, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)):
        category = Category.TIMEOUT
    elif isinstance(exc, (ConnectionError, httpx.NetworkError)):
        category = Category.CONNECTION
    elif isinstance(exc, NotImplementedError):
        category = Category.UNSUPPORTED
    elif isinstance(exc, PermissionError):
        category = Category.AUTHORIZATION
    elif isinstance(code, str) and code in _CODES:
        category = _CODES[code]
    else:
        status = status if isinstance(status, int) else code if isinstance(code, int) else 0
        category = _STATUS.get(status, _TYPES.get(name, Category.UNKNOWN))
    headers = getattr(response, "headers", None) or getattr(exc, "headers", None) or {}
    after = (
        retry_after(headers.get("retry-after", headers.get("Retry-After")))
        if hasattr(headers, "get")
        else None
    )
    return Failure(
        **ref.model_dump(),
        category=category,
        retryable=category in TRANSIENT,
        retry_after=after,
        original_type=name if name in _TYPES else None,
    )
