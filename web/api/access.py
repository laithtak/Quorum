"""Development web boundary. SDK endpoint and middleware settings stay server-side."""

import hashlib
import secrets
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

ORIGINS = frozenset(
    f"http://{host}:{port}"
    for host in ("localhost", "127.0.0.1")
    for port in (3000, 8000)
)


def cookie_name(session_id: str) -> str:
    return f"quorum_{session_id}"


def digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def owns(stored: bytes, token: str | None) -> bool:
    return bool(token and secrets.compare_digest(stored, digest(token)))


class WebInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Provider = Literal["openai", "openrouter", "google", "anthropic", "ollama"]
Model = Annotated[
    str,
    StringConstraints(
        pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.:-]*(/[A-Za-z0-9_][A-Za-z0-9_.:-]*)*$",
        max_length=200,
    ),
]


class Member(WebInput):
    provider: Provider | None = None
    model: Model | None = None
    name: str = Field(default="Member", max_length=100)
    persona: str = Field(default="", max_length=8192)
    temperature: float = Field(default=0.7, ge=0, le=2)
    max_tokens: int = Field(default=1024, ge=1, le=8192)


class WebPolicy(WebInput):
    mode: Literal["simple", "qualified", "unanimous"] = "unanimous"
    qualified_percent: int = Field(default=67, ge=51, le=100)
    min_valid: int = Field(default=2, ge=2)
    max_unresolved: int = Field(default=0, ge=0)
    stop_on_indeterminate: bool = True
    retries: int = Field(default=0, ge=0, le=1)


class Settings(WebInput):
    consensus_policy: WebPolicy | None = None
    rounds: int = Field(default=2, ge=1, le=50)
    max_rounds: int = Field(default=50, ge=1, le=50)
    until_consensus: bool = False
    parallel: bool = False
    synthesis: Literal[
        "single",
        "last-round",
        "designated",
        "rotating",
        "ranked",
        "voting",
        "consensus",
    ] = "single"
    synthesizer_index: int = Field(default=0, ge=0, le=15)


class WebConfig(WebInput):
    pack: str | None = None
    provider: Provider | None = None
    model: Model | None = None
    settings: Settings = Field(default_factory=Settings)
    counselors: list[Member] = Field(default_factory=list, max_length=16)


def web_config(config: dict) -> dict:
    """Reject unsupported fields before creating clients or retaining configuration."""
    try:
        validated = WebConfig.model_validate(config)
    except ValidationError:
        raise HTTPException(422, "Unsupported web configuration") from None
    return validated.model_dump(exclude_unset=True, exclude_none=True)
