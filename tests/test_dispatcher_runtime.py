import asyncio
import os
import secrets
import subprocess
import sys
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from app import dispatcher


def dispatcher_env():
    env = os.environ.copy()
    for name in ('JWT_SECRET_KEY', 'SECRET_KEY', 'BALLOT_DATABASE_URL', 'REDIS_WORKER_PASSWORD', 'DASHBOARD_ADMIN_TOKEN_SHA256', 'REDIS_RATE_LIMIT_PASSWORD'):
        env.pop(name, None)
    env.update(EOP_RUNTIME_ROLE='dispatcher', ENVIRONMENT='production',
               DATABASE_URL=env['TEST_POSTGRES_DISPATCHER_ROLE_URL'], REDIS_DISPATCHER_PASSWORD=secrets.token_hex(32))
    return env


def test_dispatcher_import_without_api_auth():
    result = subprocess.run([sys.executable, '-c', "import sys; import app.dispatcher; from app.config.settings import settings; assert not hasattr(settings, 'JWT_SECRET_KEY'); assert 'app.core.security' not in sys.modules; from app.core.redis_connection import redis_settings_for; assert redis_settings_for('dispatcher').username == 'eop_dispatcher'"],
                            env=dispatcher_env(), capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_dispatcher_rejects_api_secret():
    env = dispatcher_env()
    env['JWT_SECRET_KEY'] = secrets.token_hex(32)
    result = subprocess.run([sys.executable, '-c', 'import app.dispatcher'], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert 'Forbidden dispatcher environment variables' in result.stderr
    assert env['JWT_SECRET_KEY'] not in result.stderr
    env = dispatcher_env()
    env['REDIS_RATE_LIMIT_PASSWORD'] = secrets.token_hex(32)
    result = subprocess.run([sys.executable, '-c', 'import app.dispatcher'], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert 'Forbidden dispatcher environment variables' in result.stderr
    assert env['REDIS_RATE_LIMIT_PASSWORD'] not in result.stderr


def test_api_no_dispatcher_lifespan():
    from app.main import app
    assert not hasattr(app.state, 'redis_pool')
    assert not hasattr(app.state, 'outbox_task')
    from app.main import health_check
    assert asyncio.run(health_check()) == {'status': 'ok'}


@pytest.mark.asyncio
async def test_dispatcher_reconcile_windows_and_bounded_sweep(monkeypatch):
    from contextlib import asynccontextmanager
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    service = AsyncMock()
    service.reconcile_missing_events.side_effect = [1, 100, 0, 7, 0]
    service.drain_pending.return_value = 2
    monkeypatch.setattr(dispatcher, 'database_now', AsyncMock(return_value=now))
    monkeypatch.setattr(dispatcher, 'OutboxProcessorService', lambda *a, **k: service)
    @asynccontextmanager
    async def factory():
        yield object()
    pool = AsyncMock()
    state = dispatcher.DispatcherState()
    for _ in range(3):
        await dispatcher.cycle(factory, pool, state)
    assert state.cycles == 3 and state.dispatched == 6 and state.reconciled == 108
    assert service.reconcile_missing_events.await_count == 5
    assert service.reconcile_missing_events.await_args_list[0].kwargs == {'limit':100,'since':now-timedelta(hours=24)}
    assert state.sweep_due > dispatcher.time.monotonic() and not state.sweep_active
    assert all(c.kwargs == {'limit':50,'reconcile':False} for c in service.drain_pending.await_args_list)


@pytest.mark.asyncio
async def test_dispatcher_recovers_pool_and_stops(monkeypatch):
    stop = asyncio.Event()
    state = dispatcher.DispatcherState()
    pool = AsyncMock()
    attempts = 0
    async def make_pool():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError('synthetic outage')
        return pool
    async def success(*args):
        stop.set()
    monkeypatch.setattr(dispatcher, 'INTERVAL', 0.01)
    monkeypatch.setattr(dispatcher, 'cycle', success)
    await asyncio.wait_for(dispatcher.dispatch_loop(stop, state, pool_factory=make_pool), timeout=3)
    assert state.errors == 1 and attempts == 2
    pool.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_internal_health_and_metrics():
    state = dispatcher.DispatcherState()
    server = await asyncio.start_server(lambda r,w: dispatcher.serve_status(r,w,state), '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    async def fetch(path):
        reader, writer = await asyncio.open_connection('127.0.0.1', port)
        writer.write(f'GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n'.encode())
        await writer.drain()
        result = await asyncio.wait_for(reader.read(), timeout=3)
        writer.close()
        await writer.wait_closed()
        return result
    try:
        assert b'503 Service Unavailable' in await fetch('/health')
        state.last_success = dispatcher.time.monotonic()
        assert b'200 OK' in await fetch('/health')
        assert b'eop_dispatcher_healthy 1' in await fetch('/metrics')
        assert b'404 Not Found' in await fetch('/unknown')
    finally:
        server.close()
        await server.wait_closed()
