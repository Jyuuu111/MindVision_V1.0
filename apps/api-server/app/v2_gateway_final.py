"""MindVision V2 production gateway.

The V2 Harness/MCP contract is the default execution path.  The existing
database-backed routers remain mounted only for read models, knowledge-base
management and report history; they are no longer used to submit workflow
jobs from the V2 UI.
"""
import asyncio
import os
import time

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import OperationalError

from app.api.routes import init_db, router
from app.api.v2_routes_final import router as v2_router
from app.api.provider_routes import router as provider_router
from app.api.assistant_routes import router as assistant_router
from app.api.professional_routes import router as professional_router
from app.harness_worker import start_consumers
from app.core.config import get_settings

settings = get_settings()
app = FastAPI(title="MindVision Agent Harness", version="2.1.0")
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
app.include_router(router, prefix=settings.api_prefix)
app.include_router(v2_router, prefix=f"{settings.api_prefix}/api/v2")
app.include_router(provider_router, prefix=settings.api_prefix)
app.include_router(assistant_router, prefix=settings.api_prefix)
app.include_router(professional_router, prefix=settings.api_prefix)


@app.on_event("startup")
def on_startup() -> None:
    if settings.database_url.startswith("sqlite"):
        init_db()
        return
    last_error = None
    for attempt in range(1, 6):
        try:
            init_db()
            return
        except OperationalError as exc:
            last_error = exc
            time.sleep(min(attempt, 3))
    if last_error:
        raise last_error


@app.on_event("startup")
async def start_assistant_workers() -> None:
    # Bare uvicorn retains its single-process behaviour. Compose uses a separate worker service.
    app.state.assistant_workers = [] if os.getenv("MINDVISION_WORKER_MODE") == "external" else start_consumers()


@app.on_event("shutdown")
async def stop_assistant_workers() -> None:
    workers = app.state.assistant_workers
    for task in workers:
        task.cancel()
    await asyncio.gather(*workers, return_exceptions=True)

