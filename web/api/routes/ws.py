"""WebSocket streaming routes."""

from __future__ import annotations

import json
from contextlib import aclosing

from council.memory import StaleHistory
from council.models import TurnRecord
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..access import ORIGINS, cookie_name

router = APIRouter(tags=["websocket"])


@router.websocket("/ws/{session_id}")
async def deliberation_stream(websocket: WebSocket, session_id: str) -> None:
    from council.providers.contracts import NoUsableProposals, ProviderError

    from ..main import store

    origin = websocket.headers.get("origin")
    session = store.get(session_id, websocket.cookies.get(cookie_name(session_id)))
    if session is None or (origin is not None and origin not in ORIGINS):
        await websocket.close(code=1008)
        return
    await websocket.accept()

    try:
        while True:
            data = await websocket.receive_text()
            payload = json.loads(data)
            query = payload.get("query", "")
            if not query:
                await websocket.send_json({"type": "error", "message": "Missing query"})
                continue

            run = session.orchestrator.prepare(query)
            async with aclosing(run.stream()) as stream:
                async for item in stream:
                    if isinstance(item, TurnRecord):
                        await websocket.send_json(
                            {
                                "type": "turn",
                                "counselor_name": item.counselor_name,
                                "model": item.model,
                                "round": item.round,
                                "content": item.content,
                            }
                        )
                    else:
                        usage_list, total_cost = (
                            run.result.usage,
                            run.result.total_cost_usd,
                        )
                        await websocket.send_json(
                            {
                                "type": "final",
                                **(
                                    {
                                        "execution_status": run.state.value,
                                        "stopping_decision": run.result.stopping_decision,
                                    }
                                    if run.state.value != "completed"
                                    else {}
                                ),
                                **(
                                    {"cost_complete": False}
                                    if run.record and not run.record.cost_complete
                                    else {}
                                ),
                                "content": item,
                                "usage": [
                                    {
                                        "counselor_name": u.counselor_name,
                                        "model": u.model,
                                        "prompt_tokens": u.usage.prompt_tokens,
                                        "completion_tokens": u.usage.completion_tokens,
                                        "total_tokens": u.usage.total_tokens,
                                        "estimated_cost_usd": u.usage.estimated_cost_usd,
                                    }
                                    for u in usage_list
                                ],
                                "total_cost_usd": total_cost,
                            }
                        )
    except (ProviderError, NoUsableProposals):
        await websocket.send_json(
            {"type": "error", "message": "Provider execution failed"}
        )
        await websocket.close(code=1011)
    except StaleHistory:
        await websocket.send_json(
            {"type": "error", "message": "Session history changed"}
        )
        await websocket.close(code=1008)
    except WebSocketDisconnect:
        pass
