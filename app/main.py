import asyncio
import logging
import os
from contextlib import asynccontextmanager

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.config.settings import settings
from app.core.tracing import configure_tracing
from app.database import AsyncSessionLocal, ballot_engine, engine
from app.routers import (
    audit,
    auth,
    booths,
    candidates,
    constituencies,
    elections,
    outbox,
    results,
    voters,
    vote,
)
from app.services.outbox_processor_service import OutboxProcessorService
from app.utils.exceptions import AuthorizationError

logger = logging.getLogger(__name__)


async def _outbox_drain_loop(app: FastAPI) -> None:
    while True:
        try:
            redis_pool = getattr(app.state, "redis_pool", None)
            if redis_pool is None:
                redis_host = os.getenv("REDIS_HOST", settings.REDIS_HOST)
                redis_port = int(os.getenv("REDIS_PORT", settings.REDIS_PORT))
                try:
                    redis_pool = await create_pool(RedisSettings(host=redis_host, port=redis_port))
                    app.state.redis_pool = redis_pool
                except Exception:
                    logger.warning("Redis unavailable; outbox events remain pending", exc_info=True)
            async with AsyncSessionLocal() as session:
                processor = OutboxProcessorService(session=session, arq_pool=redis_pool)
                await processor.drain_pending(limit=50)
        except Exception:
            logger.exception("Outbox drain loop failed")
        await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(app: FastAPI):
    redis_host = os.getenv("REDIS_HOST", settings.REDIS_HOST)
    redis_port = int(os.getenv("REDIS_PORT", settings.REDIS_PORT))

    app.state.redis_pool = None
    app.state.outbox_task = None
    try:
        app.state.redis_pool = await create_pool(RedisSettings(host=redis_host, port=redis_port))
    except Exception:
        logger.warning("Redis unavailable at startup; outbox events will remain durable", exc_info=True)
        app.state.redis_pool = None

    app.state.outbox_task = asyncio.create_task(_outbox_drain_loop(app))

    try:
        yield
    finally:
        task = getattr(app.state, "outbox_task", None)
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        redis_pool = getattr(app.state, "redis_pool", None)
        if redis_pool is not None:
            await redis_pool.close(close_connection_pool=True)


app = FastAPI(
    title=settings.APP_NAME,
    version="0.1.0",
    description="Election Operations Platform API",
    lifespan=lifespan,
)


@app.exception_handler(AuthorizationError)
async def authorization_error_handler(request: Request, exc: AuthorizationError):
    return JSONResponse(status_code=403, content={"detail": exc.message})


configure_tracing(app, engine=engine)
configure_tracing(engine=ballot_engine)


@app.get("/health")
async def health_check():
    return {
        "status": "ok",
        "redis_connected": bool(getattr(app.state, "redis_pool", None)),
    }


app.include_router(auth.router, prefix="/auth")
app.include_router(constituencies.router, prefix="/constituencies")
app.include_router(booths.router, prefix="/booths")
app.include_router(candidates.router, prefix="/candidates")
app.include_router(voters.router, prefix="/voters")
app.include_router(elections.router)
app.include_router(vote.router)
app.include_router(results.router)
app.include_router(audit.router)
app.include_router(outbox.router)
