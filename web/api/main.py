"""FastAPI application for Council AI web UI."""

from __future__ import annotations

from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .access import ORIGINS
from .routes import council, providers, ws
from .session import SessionStore

load_dotenv()

store = SessionStore()


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    store._sessions.clear()


app = FastAPI(
    title="Council AI",
    description="Multi-model deliberation API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(ORIGINS),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT"],
    allow_headers=["Content-Type"],
)


@app.middleware("http")
async def check_origin(request: Request, call_next):
    origin = request.headers.get("origin")
    if origin is not None and origin not in ORIGINS:
        return JSONResponse({"detail": "Origin denied"}, status_code=403)
    return await call_next(request)


@app.exception_handler(RequestValidationError)
async def invalid_input(request: Request, exc: RequestValidationError):
    return JSONResponse({"detail": "Invalid request"}, status_code=422)


app.include_router(council.router)
app.include_router(providers.router)
app.include_router(ws.router)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}
