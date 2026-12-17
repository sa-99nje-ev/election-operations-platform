"""Real restricted-role PostgreSQL tests. Uses an independent disposable container."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
import secrets
import subprocess
import sys
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from testcontainers.postgres import PostgresContainer

from app.core.security import create_access_token
from app.database import get_db
from app.main import app
from app.models.audit_log import AuditLog
from app.models.outbox_event import OutboxEvent
from app.models.user import User
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.outbox_event_repository import OutboxEventRepository
from app.services import outbox_operations as ops


@pytest.fixture(scope='module')
def database_urls():
    password = secrets.token_hex(24)
    with PostgresContainer('postgres:15-alpine', username='ops_admin', password=password,
                           dbname='election_ops_test', driver='psycopg') as postgres:
        admin = make_url(postgres.get_connection_url(driver='psycopg')).set(drivername='postgresql+asyncpg')
        env = os.environ.copy()
        env.update(PGHOST=admin.host, PGPORT=str(admin.port), PGUSER=admin.username,
                   PGPASSWORD=password, PGDATABASE=admin.database, ENVIRONMENT='testing', EOP_RUNTIME_ROLE='api')
        env.pop('MIGRATION_TEST_SCHEMA', None)
        for role in ('API', 'BALLOT', 'WORKER', 'MIGRATOR', 'DASHBOARD', 'DISPATCHER'):
            env[f'ELECTION_{role}_DB_USER'] = 'ops_' + role.lower()
            env[f'ELECTION_{role}_DB_PASSWORD'] = password
        subprocess.run(['psql', '-X', '-v', 'ON_ERROR_STOP=1', '-f',
                        'scripts/postgres/docker-entrypoint/10-bootstrap-roles.sql'], env=env, check=True, timeout=60)
        migrator = admin.set(username='ops_migrator')
        env.update(DATABASE_URL=migrator.render_as_string(hide_password=False),
                   MIGRATION_DATABASE_URL=migrator.render_as_string(hide_password=False), BALLOT_DATABASE_URL='')
        for cmd in ([sys.executable, '-m', 'alembic', 'upgrade', 'head'],
                    [sys.executable, 'scripts/postgres/apply_runtime_privileges.py']):
            subprocess.run(cmd, env=env, check=True, timeout=120)
        yield admin, admin.set(username='ops_api'), admin.set(username='ops_dispatcher'), admin.set(username='ops_worker')


@pytest_asyncio.fixture
async def lab(database_urls):
    engines = [create_async_engine(url) for url in database_urls]
    admin, api, dispatcher, worker = [async_sessionmaker(engine, expire_on_commit=False) for engine in engines]
    try:
        async with admin() as session:
            # This is the independently created module-local container, not the main test DB.
            await session.execute(text('DELETE FROM audit_logs'))
            await session.execute(text('UPDATE audit_chain_state SET latest_hash=NULL, next_sequence=1 WHERE id=1'))
            await session.execute(text('DELETE FROM outbox_events'))
            await session.execute(text('DELETE FROM users'))
            actors = {role: User(id=uuid4(), username='ops-'+role, role=role, is_active=True)
                      for role in ('Admin', 'Election_Officer', 'Polling_Officer', 'Candidate', 'Voter')}
            session.add_all(actors.values())
            now = datetime.now(timezone.utc) - timedelta(minutes=10)
            events = [OutboxEvent(id=uuid4(), aggregate_id=uuid4(), event_type='test.ops', payload='secret-payload',
                                  trace_context='secret-trace', last_error='secret-error',
                                  status=status, created_at=now, available_at=now, attempts=8 if status=='FAILED' else 0,
                                  delivery_generation=2, last_dispatch_outcome='EXHAUSTED' if status=='FAILED' else 'secret-outcome')
                      for status in ('FAILED','FAILED','FAILED','PENDING','RETRY','PROCESSING','PROCESSED')]
            session.add_all(events)
            await session.commit()
        async def override():
            async with api() as session:
                try:
                    yield session
                except BaseException:
                    await session.rollback()
                    raise
        app.dependency_overrides[get_db] = override
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test') as client:
            yield client, actors, events, admin, api, dispatcher, worker
    finally:
        app.dependency_overrides.pop(get_db, None)
        for engine in engines:
            await engine.dispose()


def headers(actor):
    return {'Authorization': 'Bearer ' + create_access_token({'sub': str(actor.id)})}


@pytest.mark.asyncio
async def test_ops_authentication_and_all_non_admin_roles(lab):
    client, actors, events, *_ = lab
    paths = [('GET','/outbox',None), ('GET','/outbox/summary',None),
             ('POST','/outbox/requeue-failed',{'max':1}), ('POST',f'/outbox/{events[0].id}/requeue',None)]
    for method, path, body in paths:
        assert (await client.request(method,path,json=body)).status_code == 401
        for role, actor in actors.items():
            if role != 'Admin':
                assert (await client.request(method,path,json=body,headers=headers(actor))).status_code == 403


@pytest.mark.asyncio
async def test_ops_keyset_pagination_ties_and_redaction(lab):
    client, actors, events, *_ = lab
    auth = headers(actors['Admin'])
    seen = []
    cursor = None
    while True:
        params = {'limit': 2}
        if cursor:
            params['before_id'] = cursor
        response = await client.get('/outbox', params=params, headers=auth)
        assert response.status_code == 200, response.text
        assert 'secret-' not in response.text
        data = response.json()
        for item in data['items']:
            assert set(item) == {'id','status','attempts','delivery_generation','created_at','available_at',
                                 'locked_until','processed_at','last_dispatch_outcome'}
            seen.append(item['id'])
        cursor = data['next_before_id']
        if not cursor:
            break
        assert len(seen) <= len(events)
    assert seen == sorted((str(event.id) for event in events), reverse=True)
    filtered = await client.get('/outbox',params={'status':'FAILED'},headers=auth)
    assert {row['id'] for row in filtered.json()['items']} == {str(e.id) for e in events if e.status=='FAILED'}
    assert (await client.get('/outbox',params={'before_id':str(uuid4())},headers=auth)).status_code == 404
    for params in ({'status':'bad'},{'limit':0},{'limit':501},{'before_id':'bad'}):
        assert (await client.get('/outbox',params=params,headers=auth)).status_code == 422


@pytest.mark.asyncio
async def test_ops_summary_counts_and_database_age(lab):
    client, actors, events, admin, *_ = lab
    auth = headers(actors['Admin'])
    response = await client.get('/outbox/summary',headers=auth)
    assert response.status_code == 200
    data = response.json()
    assert data['counts'] == {'PENDING':1,'PROCESSING':1,'RETRY':1,'PROCESSED':1,'FAILED':3}
    assert data['total'] == 7 and 590 <= data['oldest_pending_age_seconds'] <= 660
    async with admin() as session:
        await session.execute(text("UPDATE outbox_events SET status='RETRY' WHERE status='PENDING'"))
        await session.commit()
    assert (await client.get('/outbox/summary',headers=auth)).json()['oldest_pending_age_seconds'] is None


@pytest.mark.asyncio
async def test_ops_bulk_bounds_atomic_audit_and_fences(lab):
    client, actors, events, admin, _, dispatcher, worker = lab
    auth = headers(actors['Admin'])
    for body in ({},{'max':0},{'max':501},{'max':True},{'max':'1'},{'max':1,'extra':0}):
        assert (await client.post('/outbox/requeue-failed',json=body,headers=auth)).status_code == 422
    response = await client.post('/outbox/requeue-failed',json={'max':2},headers=auth)
    assert response.status_code == 200, response.text
    data = response.json()
    failed = sorted((e.id for e in events if e.status=='FAILED'),key=str)
    assert data['count']==2 and {r['event_id'] for r in data['events']}=={str(x) for x in failed[:2]}
    assert all(r['delivery_generation']==3 for r in data['events'])
    async with admin() as session:
        entries = (await session.execute(select(AuditLog).order_by(AuditLog.sequence_number))).scalars().all()
        assert [e.event_type for e in entries]==['OUTBOX_REQUEUE_BATCH_2','OUTBOX_REQUEUED','OUTBOX_REQUEUED']
        assert str(entries[0].id)==data['batch_audit_id']
        assert {e.target_id for e in entries[1:]}==set(failed[:2])
        assert all(e.actor_id==actors['Admin'].id for e in entries)
        assert (await AuditLogRepository(session).verify_chain_async())['valid']
        for event_id in failed[:2]:
            event = await session.get(OutboxEvent,event_id)
            assert event.status=='RETRY' and event.attempts==0 and event.delivery_generation==3
            assert event.locked_until is None and event.last_error is None and event.last_dispatch_outcome is None
        assert (await session.get(OutboxEvent,failed[2])).status=='FAILED'
    async with dispatcher() as session:
        claimed = await OutboxEventRepository(session).claim_pending(limit=50)
        ids = {e.id for e in claimed}
        assert set(failed[:2]) <= ids
        await session.commit()
    async with worker() as session:
        repo = OutboxEventRepository(session)
        for event_id in failed[:2]:
            assert await repo.acknowledge_claim(event_id,2,1)=='STALE'
            assert await repo.acknowledge_claim(event_id,3,1)=='PROCESSED'
        await session.commit()
    response = await client.post('/outbox/requeue-failed',json={'max':500},headers=auth)
    assert response.json()['count']==1
    response = await client.post('/outbox/requeue-failed',json={'max':500},headers=auth)
    assert response.json()['count']==0


@pytest.mark.asyncio
async def test_ops_concurrent_bulk_disjoint_and_single_requeue(lab):
    client, actors, events, admin, *_ = lab
    auth = headers(actors['Admin'])
    replies = await asyncio.gather(*(client.post('/outbox/requeue-failed',json={'max':1},headers=auth) for _ in range(2)))
    assert all(r.status_code==200 and r.json()['count']==1 for r in replies)
    recovered = {r.json()['events'][0]['event_id'] for r in replies}
    assert len(recovered)==2
    remaining = next(e.id for e in events if e.status=='FAILED' and str(e.id) not in recovered)
    path = f'/outbox/{remaining}/requeue'
    replies = await asyncio.gather(*(client.post(path,headers=auth) for _ in range(2)))
    assert sorted(r.status_code for r in replies)==[200,409]
    assert (await client.post(f'/outbox/{uuid4()}/requeue',headers=auth)).status_code==404
    async with admin() as session:
        entries = (await session.execute(select(AuditLog).order_by(AuditLog.sequence_number))).scalars().all()
        assert len(entries)==7 and sum(e.event_type=='OUTBOX_REQUEUED' for e in entries)==3
        assert sum(e.event_type=='OUTBOX_REQUEUE_REJECTED' and e.outcome=='failure' for e in entries)==2
        assert (await AuditLogRepository(session).verify_chain_async())['valid']
        for e in events[:3]:
            assert (await session.get(OutboxEvent,e.id)).delivery_generation==3


@pytest.mark.asyncio
async def test_ops_audit_failure_rolls_back_single_and_bulk(lab,monkeypatch):
    client, actors, events, admin, *_ = lab
    auth = headers(actors['Admin'])
    original = AuditLogRepository.create_audit_log
    def fail_after_write(self,*args,**kwargs):
        original(self,*args,**kwargs)
        raise RuntimeError('synthetic audit failure')
    monkeypatch.setattr(AuditLogRepository,'create_audit_log',fail_after_write)
    for path,body in [('/outbox/requeue-failed',{'max':2}),(f'/outbox/{events[0].id}/requeue',None)]:
        response = await client.post(path,json=body,headers=auth)
        assert response.status_code==500
    async with admin() as session:
        assert not (await session.execute(select(AuditLog))).scalars().all()
        assert (await AuditLogRepository(session).verify_chain_async())['valid']
        for e in events[:3]:
            stored = await session.get(OutboxEvent,e.id)
            assert stored.status=='FAILED' and stored.delivery_generation==2 and stored.attempts==8


@pytest.mark.asyncio
async def test_ops_generation_ceiling_is_not_wrapped(lab):
    client, actors, events, admin, *_ = lab
    auth = headers(actors['Admin'])
    async with admin() as session:
        await session.execute(text("UPDATE outbox_events SET delivery_generation=2147483647 WHERE status='FAILED'"))
        await session.commit()
    assert (await client.post(f'/outbox/{events[0].id}/requeue',headers=auth)).status_code==409
    response = await client.post('/outbox/requeue-failed',json={'max':500},headers=auth)
    assert response.status_code==200 and response.json()['count']==0
    async with admin() as session:
        for e in events[:3]:
            stored = await session.get(OutboxEvent,e.id)
            assert stored.status=='FAILED' and stored.delivery_generation==2147483647


@pytest.mark.asyncio
async def test_ops_real_redis_arq_redelivery(lab, monkeypatch):
    from arq.worker import Worker
    from testcontainers.redis import RedisContainer
    from app.core.redis_security import JOB_PREFIX, QUEUE_NAME
    from app.services.outbox_processor_service import OutboxProcessorService
    from app.workers import voting_worker
    from app.workers.serialization import deserialize_job, serialize_job
    from tests.redis_fixture import authenticated_pools

    client, actors, events, admin, _, dispatcher, worker_factory = lab
    target = events[0].id
    async with admin() as session:
        await session.execute(text("UPDATE outbox_events SET status='PROCESSED' WHERE id != :id"), {'id':target})
        await session.commit()
    with RedisContainer('redis:7-alpine') as redis:
        pool, worker_pool = await authenticated_pools(redis.get_container_host_ip(), int(redis.get_exposed_port(6379)))
        worker = None
        try:
            # Retain an old-generation job. Requeue must publish an independent identity.
            old = await pool.enqueue_job('process_outbox_event', {'event_id':str(target),'delivery_generation':2,
                                         'claim_attempt':8,'trace_context':{}}, _job_id=f'{JOB_PREFIX}-{target}-g2-a8')
            assert old is not None
            reply = await client.post('/outbox/requeue-failed',json={'max':1},headers=headers(actors['Admin']))
            assert reply.status_code==200 and reply.json()['count']==1
            published = []
            class CapturingQueue:
                async def enqueue_job(self, *args, **kwargs):
                    job = await pool.enqueue_job(*args, **kwargs)
                    published.append(job)
                    return job
            async with dispatcher() as session:
                assert await OutboxProcessorService(session,CapturingQueue()).drain_pending(reconcile=False)==1
            assert len(published)==1 and published[0].job_id==f'{JOB_PREFIX}-{target}-g3-a1'
            new = published[0]
            monkeypatch.setattr(voting_worker,'AsyncSessionLocal',worker_factory)
            worker = Worker(functions=voting_worker.WorkerSettings.functions,redis_pool=worker_pool,
                            queue_name=QUEUE_NAME,job_serializer=serialize_job,job_deserializer=deserialize_job,
                            burst=True,handle_signals=False,poll_delay=0.1)
            await worker.async_run()
            assert worker.jobs_complete==2
            assert (await old.result(timeout=5))['status']=='STALE'
            assert (await new.result(timeout=5))['status']=='PROCESSED'
            async with admin() as session:
                e=await session.get(OutboxEvent,target)
                assert e.status=='PROCESSED' and e.delivery_generation==3 and e.attempts==1
                assert (await AuditLogRepository(session).verify_chain_async())['valid']
        finally:
            if worker is not None and sys.platform != 'win32':
                await worker.close()
            elif worker is not None:
                await asyncio.gather(*worker.tasks.values())
                await worker_pool.delete(worker.health_check_key)
                await worker_pool.aclose()
            else:
                await worker_pool.aclose()
            await pool.aclose()
