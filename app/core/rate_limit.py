"""SlowAPI fixed-window Redis limits, with a separate ACL identity and fail-open storage outage policy."""
import hashlib
import hmac
import os
from urllib.parse import quote
from fastapi import Depends, Request
from slowapi import Limiter
from app.api.deps import get_current_user
from app.config.settings import require_api_settings
from app.models.user import User

settings = require_api_settings()
_test_namespace = ''  # Tests replace this per case, never runtime configuration.


def _identity(kind, value):
    return hmac.new(settings.JWT_SECRET_KEY.encode(),f'{_test_namespace}:{kind}:{value}'.encode(),hashlib.sha256).hexdigest()


def client_ip(request: Request):
    # ASGI peer after the existing trusted-proxy boundary, not raw caller headers.
    return _identity('ip',request.client.host if request.client else 'unknown')


def voter_key(request: Request):
    return _identity('account',str(request.state.rate_limit_actor))


async def prepare_ballot_limit(request: Request, actor: User=Depends(get_current_user)):
    request.state.rate_limit_actor=actor.id


class OutageSafeLimiter(Limiter):
    """Compatibility with pinned SlowAPI 0.1.10's decorator response path.

    When storage fails, SlowAPI's configured swallow_errors policy can return
    before assigning view_rate_limit. The decorator still reads that attribute
    even when headers are disabled. Initialize it per request before delegating.
    This does not catch or suppress RateLimitExceeded, alter storage, or change
    any rate-limit configuration. The parent remains responsible for enforcement.
    Recheck this private-hook compatibility when upgrading SlowAPI.
    """

    def _check_request_limit(self, request, endpoint_func, in_middleware=True):
        request.state.view_rate_limit = None
        return super()._check_request_limit(request, endpoint_func, in_middleware)


def make_limiter(uri):
    options={'key_prefix':'LIMITER','socket_connect_timeout':0.25,'socket_timeout':0.25,'retry_on_timeout':False} if uri.startswith('redis://') else {}
    return OutageSafeLimiter(key_func=client_ip,storage_uri=uri,storage_options=options,strategy='fixed-window',key_prefix='eop-v1',headers_enabled=False,swallow_errors=True,in_memory_fallback_enabled=False)


def storage_uri():
    if settings.ENVIRONMENT=='testing':
        # CI and isolated integration tests use a local in-process limiter by default.
        # The dedicated Redis integration test exercises this same factory with real ACLs.
        return 'memory://'
    secret=settings.REDIS_RATE_LIMIT_PASSWORD
    if not secret or not secret.get_secret_value():
        if settings.ENVIRONMENT in ('production','staging'):
            raise RuntimeError('Rate-limit Redis credentials required')
        return 'memory://'
    return f'redis://ratelimit:{quote(secret.get_secret_value(),safe="")}@{settings.REDIS_RATE_LIMIT_HOST}:{settings.REDIS_RATE_LIMIT_PORT}/0'


limiter=make_limiter(storage_uri())
