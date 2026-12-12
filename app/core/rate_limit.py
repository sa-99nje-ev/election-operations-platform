"""Shared PostgreSQL fixed-window request limits (synthetic local deployment)."""
import hashlib
import hmac
from fastapi import Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.config.settings import require_api_settings
from app.database import get_db
from app.models.user import User

settings = require_api_settings()


async def enforce(db, kind, identity, limit):
    # Local legacy unit tests run against SQLite; PostgreSQL integration tests
    # exercise the actual distributed implementation. No production bypass.
    if db.get_bind().dialect.name != 'postgresql':
        if settings.ENVIRONMENT == 'testing':
            return
        raise RuntimeError('PostgreSQL limiter required')
    bucket=hmac.new(settings.JWT_SECRET_KEY.encode(),(kind+':'+identity).encode(),hashlib.sha256).hexdigest()
    # Database clock, fixed 60-second window; commit counters even for rejected requests.
    start=int(await db.scalar(text('SELECT floor(extract(epoch FROM clock_timestamp()) / 60)::bigint * 60')))
    hits=await db.scalar(text('''INSERT INTO auth_rate_windows(bucket,window_start,hits) VALUES (:key,:start,1)
      ON CONFLICT (bucket,window_start) DO UPDATE SET hits=LEAST(auth_rate_windows.hits+1,:cap)
      RETURNING hits'''),{'key':bucket,'start':start,'cap':limit+1})
    # Bounded cleanup; no deletion of active windows or user records.
    await db.execute(text('''DELETE FROM auth_rate_windows WHERE (bucket,window_start) IN
       (SELECT bucket,window_start FROM auth_rate_windows WHERE window_start < :cut ORDER BY window_start LIMIT 100 FOR UPDATE SKIP LOCKED)'''),{'cut':start-120})
    await db.commit()
    if hits>limit:
        raise HTTPException(429,'Too many requests',headers={'Retry-After':'60'})


def ip_limit(kind, limit):
    async def dependency(request: Request, db: AsyncSession=Depends(get_db)):
        # Use the ASGI peer, not a caller-controlled header. Gunicorn/Caddy trust boundary stays intact.
        await enforce(db,kind,request.client.host if request.client else 'unknown',limit)
    return dependency


async def ballot_limit(db: AsyncSession=Depends(get_db), actor: User=Depends(get_current_user)):
    # No ballot selection or request body is used as the limiter identity.
    await enforce(db,'ballot',str(actor.id),10)
