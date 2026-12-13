"""In-memory session store for the web API."""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass, field
from typing import Any

from council.config import build_from_dict
from council.memory import ConversationMemory
from council.orchestrator import Orchestrator
from fastapi import HTTPException

from .access import digest, owns, web_config


def build_web(config: dict) -> Orchestrator:
    try:
        return build_from_dict(config)
    except (ValueError, KeyError, TypeError, ImportError):
        raise HTTPException(422, "Invalid or unavailable web configuration") from None


@dataclass
class Session:
    owner_digest: bytes = field(repr=False)
    orchestrator: Orchestrator
    memory: ConversationMemory
    config: dict[str, Any] = field(default_factory=dict)


class SessionStore:
    """Simple in-memory session manager."""

    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}

    def create(self, config: dict[str, Any]) -> tuple[str, str]:
        config = web_config(config)
        token = secrets.token_urlsafe(32)
        session_id = str(uuid.uuid4())
        memory = ConversationMemory(session_id=uuid.UUID(session_id))
        orchestrator = build_web(config)
        orchestrator.memory = memory
        self._sessions[session_id] = Session(
            owner_digest=digest(token),
            orchestrator=orchestrator,
            memory=memory,
            config=config,
        )
        return session_id, token

    def get(self, session_id: str, token: str | None) -> Session | None:
        session = self._sessions.get(session_id)
        return session if session and owns(session.owner_digest, token) else None

    def update_config(
        self, session_id: str, config: dict[str, Any], token: str | None
    ) -> bool:
        session = self.get(session_id, token)
        if not session:
            return False
        config = web_config(config)
        memory = session.memory
        orchestrator = build_web(config)
        orchestrator.memory = memory
        session.orchestrator = orchestrator
        session.config = config
        return True

    def delete(self, session_id: str, token: str | None) -> bool:
        if self.get(session_id, token):
            del self._sessions[session_id]
            return True
        return False
