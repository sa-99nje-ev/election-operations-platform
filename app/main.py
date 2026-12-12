from app.core.rate_limit import limiter

from fastapi import FastAPI
from starlette.middleware.trustedhost import TrustedHostMiddleware
from app.core.http_security import HttpSecurityMiddleware

from app.config.settings import require_api_settings
from app.core.tracing import configure_tracing
from app.database import ballot_engine, engine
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
    users,
    vote,
)
from app.core.error_handlers import register_error_handlers

settings = require_api_settings()
app = FastAPI(
    title=settings.APP_NAME,
    version="0.1.0",
    description="Election Operations Platform API",
    root_path=settings.EOP_API_ROOT_PATH,
)
app.state.limiter = limiter
app.add_middleware(HttpSecurityMiddleware)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.ALLOWED_HOSTS)


register_error_handlers(app)


configure_tracing(app, engine=engine)
configure_tracing(engine=ballot_engine)


@app.get("/health")
async def health_check():
    return {"status": "ok"}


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
app.include_router(users.router)
