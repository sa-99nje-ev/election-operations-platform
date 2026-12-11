import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.core.http_security import HttpSecurityMiddleware, MAX_BODY


@pytest.mark.asyncio
async def test_body_limit_and_headers():
    app = FastAPI()
    app.add_middleware(HttpSecurityMiddleware)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['test'])
    calls = []

    @app.post('/echo')
    async def echo(request: Request):
        body = await request.body()
        calls.append(len(body))
        return {'size': len(body)}

    async def chunked():
        yield b'x' * MAX_BODY
        yield b'y'

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        exact = await client.post('/echo', content=b'x' * MAX_BODY)
        assert exact.status_code == 200 and exact.json()['size'] == MAX_BODY
        for payload in (b'x' * (MAX_BODY + 1), chunked()):
            rejected = await client.post('/echo', content=payload)
            assert rejected.status_code == 413
            assert rejected.headers['cache-control'] == 'no-store'
        assert calls == [MAX_BODY]
        assert exact.headers['x-frame-options'] == 'DENY'
        assert exact.headers['x-content-type-options'] == 'nosniff'
        assert exact.headers['referrer-policy'] == 'no-referrer'
        assert 'frame-ancestors' in exact.headers['content-security-policy']
        assert (await client.get('/echo', headers={'Host': 'untrusted.invalid'})).status_code == 400
