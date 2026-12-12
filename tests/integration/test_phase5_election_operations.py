"""Phase 5 acceptance tests against the real restricted PostgreSQL role."""
import asyncio
import hashlib
import json
import os
from uuid import uuid4, UUID
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from sqlalchemy.orm import Session
from app.main import app
from app.database import get_ballot_db
from app.core.security import create_access_token
from app.repositories.audit_log_repository import AuditLogRepository
from tests.integration.test_user_administration import users_env  # noqa: F401
from tests.integration.test_bootstrap_admin import bootstrap_database  # noqa: F401


async def request(client,method,path,headers,body=None,expected=200,**kwargs):
    r=await client.request(method,path,headers=headers,json=body,**kwargs)
    assert r.status_code==expected,(method,path,r.status_code,r.text)
    # The injected unhandled exception deliberately returns HTTP 500, not JSON.
    if expected == 500:
        return None
    return r.json() if r.content else None


def seed_candidate(owner,district):
    ident=uuid4()
    with owner.begin() as c:
        c.execute(text("INSERT INTO candidates(id,national_id,full_name,party,constituency_id) VALUES (:id,:nid,'Synthetic','Synthetic',:scope)"),{'id':ident,'nid':'SYN-'+ident.hex,'scope':district})
    return ident


async def create_election(client,headers):
    return UUID((await request(client,'POST','/elections',headers,{'name':'Synthetic '+uuid4().hex},201))['id'])


async def status(client,headers,election,state,expected=200):
    return await request(client,'POST',f'/elections/{election}/status',headers,{'status':state},expected)


def seed_booth(owner,district):
    ident=uuid4()
    with owner.begin() as c:
        c.execute(text("INSERT INTO polling_booths(id,booth_code,location,capacity,constituency_id,status) VALUES (:id,:code,'Synthetic',100,:scope,'OPEN')"),{'id':ident,'code':'SYN-'+ident.hex[:16],'scope':district})
    return ident


def bind_voter(owner,district,user):
    ident=uuid4()
    with owner.begin() as c:
        c.execute(text("INSERT INTO voters(id,national_id,full_name,dob,constituency_id,status,user_id) VALUES (:id,:nid,'Synthetic','1990-01-01',:scope,'active',:user)"),{'id':ident,'nid':'SYN-'+ident.hex,'scope':district,'user':user})
    return ident


def auth(ident):
    return {'Authorization':'Bearer '+create_access_token({'sub':str(ident)})}


async def register(client,headers,e,candidate,expected=201):
    return await request(client,'POST',f'/elections/{e}/candidates',headers,{'candidate_id':str(candidate)},expected)


@pytest.mark.asyncio
async def test_election_isolation_results_certification_and_shared_booths(users_env,monkeypatch):
    client,admin,owner,api,actor,district,other,voter_user=users_env
    a,b=seed_candidate(owner,district),seed_candidate(owner,district)
    booth=seed_booth(owner,district); voter=bind_voter(owner,district,voter_user)
    e1,e2=await create_election(client,admin),await create_election(client,admin)
    for e,ids in ((e1,[a,b]),(e2,[b])):
        for c in ids: await register(client,admin,e,c)
        await status(client,admin,e,'SCHEDULED'); await status(client,admin,e,'OPEN')
    # Restricted ballot runtime; never use the owner for API writes.
    ballot=make_url(os.environ['TEST_POSTGRES_BALLOT_ROLE_URL']).set(database=api.url.database)
    engine=create_async_engine(ballot,hide_parameters=True)
    factory=async_sessionmaker(engine,expire_on_commit=False)
    async def override():
        async with factory() as s: yield s
    monkeypatch.setitem(app.dependency_overrides,get_ballot_db,override)
    try:
        h=auth(voter_user)
        def body(e,c): return {'voter_id':str(voter),'candidate_id':str(c),'booth_id':str(booth),'election_id':str(e),'idempotency_key':uuid4().hex}
        await request(client,'POST','/vote/cast',h,body(e2,a),422)
        first=await request(client,'POST','/vote/cast',h,body(e1,a),200)
        assert first['status']=='COMMITTED'
        for e,total in ((e1,1),(e2,0)):
            result=await request(client,'GET',f'/elections/{e}/results',admin)
            assert result['total_votes']==total and result['status']=='provisional'
        assert sorted(x['votes'] for x in (await request(client,'GET',f'/elections/{e1}/results',admin))['candidates'])==[0,1]
        await request(client,'GET',f'/elections/{e1}/results',h,expected=403)
        await register(client,admin,e1,b,409)
        await status(client,admin,e1,'CLOSED')
        with owner.connect() as c: assert c.scalar(text('SELECT status FROM polling_booths WHERE id=:id'),{'id':booth})=='OPEN'
        await request(client,'POST','/vote/cast',h,body(e1,b),409)
        await request(client,'POST','/vote/cast',h,body(e2,b),200)
        await status(client,admin,e1,'CERTIFIED')
        final=await request(client,'GET',f'/elections/{e1}/results/final',h)
        assert final['results']['total_votes']==1
        with Session(owner) as s:
            snapshot=s.execute(text('SELECT snapshot_json,snapshot_sha256,audit_sequence FROM result_snapshots WHERE election_id=:e'),{'e':e1}).one()
            assert hashlib.sha256(snapshot.snapshot_json.encode()).hexdigest()==snapshot.snapshot_sha256==final['snapshot_sha256']
            entry=s.execute(text('SELECT details,hash_version FROM audit_logs WHERE sequence_number=:n'),{'n':snapshot.audit_sequence}).one()
            assert entry.hash_version==2 and json.loads(entry.details)['snapshot_sha256']==snapshot.snapshot_sha256
            assert AuditLogRepository(s).verify_chain()['valid']
        await status(client,admin,e1,'CERTIFIED',409)
        await status(client,admin,e2,'CLOSED')
        with owner.connect() as c: assert c.scalar(text('SELECT status FROM polling_booths WHERE id=:id'),{'id':booth})=='CLOSED'
        async with api.connect() as c:
            with pytest.raises(DBAPIError): await c.execute(text("UPDATE result_snapshots SET snapshot_json='{}' WHERE false"))
            await c.rollback()
            with pytest.raises(DBAPIError): await c.execute(text('DELETE FROM result_snapshots WHERE false'))
            await c.rollback()
    finally: await engine.dispose()


@pytest.mark.asyncio
async def test_open_preconditions_withdrawal_and_cap(users_env):
    client,admin,owner,_,_,district,other,_=users_env
    e=await create_election(client,admin)
    await status(client,admin,e,'SCHEDULED')
    await status(client,admin,e,'OPEN',409)
    seed_booth(owner,district)
    await status(client,admin,e,'OPEN',409)
    ids=[seed_candidate(owner,district) for _ in range(30)]
    replies=await asyncio.gather(*(client.post(f'/elections/{e}/candidates',headers=admin,json={'candidate_id':str(i)}) for i in ids))
    assert sum(r.status_code==201 for r in replies)==20 and sum(r.status_code==409 for r in replies)==10
    selected=next(i for i,r in zip(ids,replies) if r.status_code==201)
    await request(client,'DELETE',f'/elections/{e}/candidates/{selected}',admin)
    await status(client,admin,e,'OPEN')
    await request(client,'DELETE',f'/elections/{e}/candidates/{selected}',admin,expected=409)


@pytest.mark.asyncio
async def test_scoped_cursor_lists_and_masked_voters(users_env):
    client,admin,owner,_,_,district,other,voter_user=users_env
    own=bind_voter(owner,district,voter_user)
    with owner.begin() as c:
        outside=uuid4(); officer=uuid4()
        c.execute(text("INSERT INTO voters(id,national_id,full_name,dob,constituency_id,status) VALUES (:id,'SYN-PRIVATE','Synthetic','1990-01-01',:scope,'active')"),{'id':outside,'scope':other})
        c.execute(text("INSERT INTO users(id,username,role,is_active,constituency_id) VALUES (:id,:name,'Polling_Officer',true,:scope)"),{'id':officer,'name':'matrix-'+officer.hex,'scope':district})
    h=auth(officer)
    result=await request(client,'GET','/voters',h)
    assert {x['id'] for x in result['items']}=={str(own)}
    assert all(x['national_id'].startswith('X') for x in result['items'])
    await request(client,'GET','/voters',h,expected=403,params={'constituency_id':str(other)})
    first=await request(client,'GET','/voters',admin,params={'limit':1})
    assert first['next_cursor']
    second=await request(client,'GET','/voters',admin,params={'limit':1,'cursor':first['next_cursor']})
    assert first['items'][0]['id']!=second['items'][0]['id']
    await request(client,'GET','/voters',admin,expected=422,params={'limit':1,'cursor':first['next_cursor'],'constituency_id':str(district)})
    await request(client,'GET','/voters',h,expected=422,params={'cursor':first['next_cursor']})


@pytest.mark.asyncio
async def test_certification_audit_failure_rolls_back(users_env,monkeypatch):
    client,admin,owner,*_=users_env
    e=await create_election(client,admin)
    with owner.begin() as c: c.execute(text("UPDATE elections SET status='CLOSED' WHERE id=:id"),{'id':e})
    original=AuditLogRepository.create_audit_log
    injected = []
    def fail(*a,**kw):
        result=original(*a,**kw)
        if result.event_type=='ELECTION_CERTIFIED':
            injected.append(result.event_type)
            raise RuntimeError('synthetic injected audit failure')
        return result
    monkeypatch.setattr(AuditLogRepository,'create_audit_log',fail)
    await status(client,admin,e,'CERTIFIED',500)
    assert injected == ['ELECTION_CERTIFIED'], 'Expected audit fault was not reached'
    with owner.connect() as c:
        assert c.scalar(text('SELECT status FROM elections WHERE id=:id'),{'id':e})=='CLOSED'
        assert c.scalar(text('SELECT count(*) FROM result_snapshots WHERE election_id=:id'),{'id':e})==0
        assert c.scalar(text("SELECT count(*) FROM audit_logs WHERE event_type='ELECTION_CERTIFIED'"))==0


def test_m05_backfill_and_composite_fk(monkeypatch):
    from alembic import command
    from tests.integration.test_postgres_migrations import phase2b_schema,_phase2b_seed
    with phase2b_schema(monkeypatch) as (engine,schema,config):
        ids=_phase2b_seed(engine,schema)
        command.upgrade(config,'head')
        with engine.connect() as c:
            c.execute(text(f'SET search_path TO "{schema}"'))
            assert tuple(c.execute(text('SELECT election_id,candidate_id,constituency_id,status,registered_by FROM election_candidates')).one())==(ids['election'],ids['candidate'],ids['district'],'REGISTERED',None)
            assert c.scalar(text("SELECT convalidated FROM pg_constraint WHERE conrelid='voting_records'::regclass AND conname='fk_vote_election_candidate'"))
        command.downgrade(config,'a7b04d9c8e65'); command.upgrade(config,'head')
        with engine.connect() as c:
            c.execute(text(f'SET search_path TO "{schema}"'))
            assert c.scalar(text('SELECT count(*) FROM voting_records'))==1
