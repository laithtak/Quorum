"""Council configuration and deliberation routes."""

from __future__ import annotations

from council.memory import StaleHistory
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from ..access import cookie_name
from ..session import SessionStore

router = APIRouter(prefix="/api/council", tags=["council"])


class ConfigureRequest(BaseModel):
    config: dict


class ConfigureResponse(BaseModel):
    session_id: str


class AskRequest(BaseModel):
    session_id: str
    query: str


class AskResponse(BaseModel):
    final_response: str
    turns: list[dict]
    usage: list[dict]
    total_cost_usd: float
    execution_status: str
    cost_complete: bool
    stopping_decision: str | None


def get_store() -> SessionStore:
    from ..main import store

    return store


@router.post("/configure", response_model=ConfigureResponse)
async def configure(
    req: ConfigureRequest, request: Request, response: Response
) -> ConfigureResponse:
    session_id, token = get_store().create(req.config)
    response.set_cookie(
        cookie_name(session_id),
        token,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
    )
    response.headers["Cache-Control"] = "no-store"
    return ConfigureResponse(session_id=session_id)


@router.post("/ask", response_model=AskResponse)
async def ask(req: AskRequest, request: Request) -> AskResponse:
    session = get_store().get(
        req.session_id, request.cookies.get(cookie_name(req.session_id))
    )
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    from council.providers.contracts import NoUsableProposals, ProviderError

    try:
        result = await session.orchestrator.deliberate(req.query)
    except (ProviderError, NoUsableProposals):
        raise HTTPException(502, "Provider execution failed") from None
    except StaleHistory as exc:
        raise HTTPException(status_code=409, detail="Session history changed") from exc
    assert result.execution is not None
    return AskResponse(
        execution_status=result.execution.state.value,
        cost_complete=result.execution.cost_complete,
        stopping_decision=result.stopping_decision,
        final_response=result.final_response,
        turns=[
            {
                "counselor_name": t.counselor_name,
                "model": t.model,
                "round": t.round,
                "content": t.content,
            }
            for t in result.turns
        ],
        usage=[
            {
                "counselor_name": u.counselor_name,
                "model": u.model,
                "prompt_tokens": u.usage.prompt_tokens,
                "completion_tokens": u.usage.completion_tokens,
                "total_tokens": u.usage.total_tokens,
                "estimated_cost_usd": u.usage.estimated_cost_usd,
            }
            for u in result.usage
        ],
        total_cost_usd=result.total_cost_usd,
    )


@router.get("/config/{session_id}")
async def get_config(session_id: str, request: Request, response: Response) -> dict:
    session = get_store().get(session_id, request.cookies.get(cookie_name(session_id)))
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    response.headers["Cache-Control"] = "no-store"
    return session.config


@router.put("/config/{session_id}")
async def update_config(
    session_id: str, req: ConfigureRequest, request: Request
) -> dict:
    if not get_store().update_config(
        session_id, req.config, request.cookies.get(cookie_name(session_id))
    ):
        raise HTTPException(status_code=404, detail="Session not found")
    return {"status": "ok"}
