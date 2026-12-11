"""Independent durable outbox dispatcher. No API authentication settings are loaded."""
import asyncio
import logging
import signal
import time
from dataclasses import dataclass
from datetime import timedelta

from app.config.settings import DispatcherRuntimeSettings, settings
from app.core.redis_connection import create_eop_pool, redis_settings_for
from app.core.tracing import configure_tracing
from app.database import AsyncSessionLocal, engine
from app.repositories.outbox_event_repository import database_now
from app.services.outbox_processor_service import OutboxProcessorService

logger = logging.getLogger(__name__)
INTERVAL = 2
BATCH = 50
SWEEP_INTERVAL = 6 * 3600


@dataclass
class DispatcherState:
    cycles: int = 0
    errors: int = 0
    dispatched: int = 0
    reconciled: int = 0
    last_success: float | None = None
    sweep_due: float = 0
    sweep_active: bool = False

    def healthy(self) -> bool:
        return self.last_success is not None and time.monotonic() - self.last_success < 30

    def metrics(self) -> str:
        return (f"eop_dispatcher_cycles_total {self.cycles}\n"
                f"eop_dispatcher_errors_total {self.errors}\n"
                f"eop_dispatcher_dispatched_total {self.dispatched}\n"
                f"eop_dispatcher_reconciled_total {self.reconciled}\n"
                f"eop_dispatcher_healthy {int(self.healthy())}\n")


async def cycle(factory, pool, state: DispatcherState) -> None:
    """Bound each reconcile pass, and continue historical sweeps across cycles."""
    await asyncio.wait_for(pool.ping(), timeout=3)
    async with factory() as session:
        service = OutboxProcessorService(session, arq_pool=pool)
        now = await database_now(session)
        state.reconciled += await service.reconcile_missing_events(limit=100, since=now - timedelta(hours=24))
        if time.monotonic() >= state.sweep_due:
            state.sweep_active = True
        if state.sweep_active:
            count = await service.reconcile_missing_events(limit=100)
            state.reconciled += count
            if count < 100:
                state.sweep_active = False
                state.sweep_due = time.monotonic() + SWEEP_INTERVAL
        state.dispatched += await service.drain_pending(limit=BATCH, reconcile=False)
    state.cycles += 1
    state.last_success = time.monotonic()


async def serve_status(reader, writer, state: DispatcherState) -> None:
    """Small internal-only HTTP status surface, no user or event data."""
    try:
        request = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), timeout=2)
        line = request.split(b'\r\n', 1)[0].split()
        path = line[1] if len(line) == 3 and line[0] == b'GET' else b''
        if path == b'/health':
            status, body = ('200 OK', 'ok\n') if state.healthy() else ('503 Service Unavailable', 'unavailable\n')
        elif path == b'/metrics':
            status, body = '200 OK', state.metrics()
        else:
            status, body = '404 Not Found', 'not found\n'
        payload = body.encode('ascii')
        writer.write(f'HTTP/1.1 {status}\r\nContent-Type: text/plain\r\nContent-Length: {len(payload)}\r\nConnection: close\r\n\r\n'.encode('ascii') + payload)
        await asyncio.wait_for(writer.drain(), timeout=2)
    except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
        pass
    finally:
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), timeout=1)
        except (TimeoutError, OSError):
            pass


async def dispatch_loop(stop: asyncio.Event, state: DispatcherState, factory=AsyncSessionLocal, pool_factory=None) -> None:
    pool = None
    if pool_factory is None:
        async def pool_factory():
            return await create_eop_pool(redis_settings_for('dispatcher'))
    try:
        while not stop.is_set():
            try:
                if pool is None:
                    pool = await asyncio.wait_for(pool_factory(), timeout=5)
                await cycle(factory, pool, state)
            except Exception:
                state.errors += 1
                state.last_success = None
                logger.warning('Dispatcher cycle failed; durable claims remain recoverable')
                if pool is not None:
                    try:
                        await asyncio.wait_for(pool.aclose(), timeout=1)
                    except Exception:
                        pass
                    pool = None
            try:
                await asyncio.wait_for(stop.wait(), timeout=INTERVAL)
            except TimeoutError:
                pass
    finally:
        if pool is not None:
            try:
                await asyncio.wait_for(pool.aclose(), timeout=1)
            except Exception:
                logger.warning('Dispatcher Redis close did not complete')


async def run() -> None:
    if not isinstance(settings, DispatcherRuntimeSettings):
        raise RuntimeError('Dispatcher requires EOP_RUNTIME_ROLE=dispatcher')
    configure_tracing(service_name='election-dispatcher', engine=engine)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    state = DispatcherState()
    server = await asyncio.start_server(lambda r, w: serve_status(r, w, state), '0.0.0.0', 9100, limit=4096)  # nosec B104: private Compose network
    task = asyncio.create_task(dispatch_loop(stop, state))
    try:
        await stop.wait()
        # Finish current batch if possible; unresolved claims are reclaimed by lease expiry.
        try:
            await asyncio.wait_for(task, timeout=7)
        except TimeoutError:
            logger.warning('Shutdown deadline reached; outstanding claims will recover by lease')
    finally:
        server.close()
        await server.wait_closed()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await asyncio.wait_for(engine.dispose(), timeout=1)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
