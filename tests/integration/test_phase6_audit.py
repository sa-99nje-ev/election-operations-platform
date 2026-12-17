"""Phase 6 security tests on isolated synthetic PostgreSQL plus offline tamper fixtures."""
import asyncio
import copy
import json
import os
from uuid import uuid4
from datetime import datetime,timezone
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from sqlalchemy.engine import make_url
from app.repositories.audit_log_repository import AuditLogRepository
from tests.integration.test_bootstrap_admin import bootstrap_database  # noqa: F401
from tests.integration.test_user_administration import users_env  # noqa: F401
from tools.audit_verifier import verify_bundle, entry_hash, verify_proof, merkle, canonical
from tools.audit_checkpoint import checkpoint, key_info
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.exceptions import InvalidSignature
import psycopg
from psycopg.rows import dict_row


@pytest.mark.asyncio
async def test_restricted_api_cannot_mutate_audit_and_function_rejects_arbitrary_metadata(users_env):
    _,_,owner,api,actor,*_=users_env
    async with api.connect() as c:
        for table in ('audit_logs','audit_chain_state','audit_checkpoints'):
            for privilege in ('INSERT','UPDATE','DELETE','TRUNCATE'):
                assert not await c.scalar(text('SELECT has_table_privilege(current_user,:t,:p)'),{'t':table,'p':privilege})
        for sql in ('DELETE FROM audit_logs WHERE false','UPDATE audit_chain_state SET next_sequence=1 WHERE false','INSERT INTO audit_logs DEFAULT VALUES','UPDATE audit_logs SET entry_hash=\'bad\' WHERE false','INSERT INTO audit_checkpoints DEFAULT VALUES'):
            with pytest.raises(DBAPIError):await c.execute(text(sql))
            await c.rollback()
        assert await c.scalar(text("SELECT has_function_privilege(current_user,'public.eop_audit_append(text,uuid,uuid,text,text)','EXECUTE')"))
        with pytest.raises(DBAPIError):
            await c.execute(text("SELECT public.eop_audit_append('UNREVIEWED_EVENT',:actor,NULL,'success','{}')"),{'actor':actor})
        await c.rollback()
        with pytest.raises(DBAPIError):
            await c.execute(text("SELECT public.eop_audit_append('USER_UPDATED',:actor,NULL,'success',:d)"),{'actor':actor,'d':'{"password":"synthetic"}'})
        await c.rollback()
    with Session(owner) as s:assert AuditLogRepository(s).verify_chain()['valid']


@pytest.mark.asyncio
async def test_database_append_concurrency_mixed_hashes_and_rollback(users_env):
    _,_,owner,api,actor,*_=users_env
    # Insert one legacy-format entry through the migration owner before concurrent runtime appends.
    with Session(owner) as s:
        seq,prev=s.execute(text('SELECT next_sequence,latest_hash FROM audit_chain_state WHERE id=1 FOR UPDATE')).one()
        ident=uuid4();ts=datetime.now(timezone.utc)
        h=AuditLogRepository._compute_entry_hash(ident,seq,'LEGACY_TEST',actor,None,'success',None,prev,ts)
        s.execute(text("INSERT INTO audit_logs(id,sequence_number,event_type,actor_id,outcome,previous_hash,entry_hash,created_at,hash_version) VALUES (:i,:n,'LEGACY_TEST',:a,'success',:p,:h,:t,1)"),{'i':ident,'n':seq,'a':actor,'p':prev,'h':h,'t':ts})
        s.execute(text('UPDATE audit_chain_state SET next_sequence=:n,latest_hash=:h WHERE id=1'),{'n':seq+1,'h':h});s.commit()
        before=s.scalar(text('SELECT count(*) FROM audit_logs'))
        assert AuditLogRepository(s).verify_chain()['valid']
    factory=async_sessionmaker(api,expire_on_commit=False)
    async def append(commit):
        async with factory() as s:
            result=await s.run_sync(lambda sync:AuditLogRepository(sync).create_audit_log('USER_UPDATED',actor,uuid4(),'success'))
            assert result.hash_version==2 and result.details=='{}' and result.ip_address is None
            if commit:await s.commit()
            else:await s.rollback()
    await asyncio.gather(*(append(True) for _ in range(50)))
    await append(False)
    with Session(owner) as s:
        assert s.scalar(text('SELECT count(*) FROM audit_logs'))==before+50
        assert AuditLogRepository(s).verify_chain()['valid']


@pytest.mark.asyncio
async def test_administrative_audit_coverage_and_atomic_failure(users_env,monkeypatch):
    client,headers,owner,_,actor,district,*_=users_env
    booth={'booth_code':'SYN-'+uuid4().hex[:12].upper(),'location':'Synthetic','capacity':10,'constituency_id':str(district)}
    r=await client.post('/booths/',headers=headers,json=booth);assert r.status_code==201,r.text
    bid=r.json()['id']
    assert (await client.post('/booths/'+bid+'/status',headers=headers,json={'status':'OPEN'})).status_code==200
    cand={'national_id':'SYN-'+uuid4().hex,'full_name':'Synthetic','party':'Synthetic','constituency_id':str(district)}
    assert (await client.post('/candidates/',headers=headers,json=cand)).status_code==201
    with Session(owner) as s:
        events=set(s.execute(text('SELECT event_type FROM audit_logs')).scalars())
        assert {'BOOTH_CREATED','BOOTH_STATUS_CHANGED','CANDIDATE_REGISTERED'}<=events
        assert AuditLogRepository(s).verify_chain()['valid']
    original=AuditLogRepository.create_audit_log;injected=[]
    def fail(*a,**kw):
        row=original(*a,**kw)
        if row.event_type=='CONSTITUENCY_CREATED':injected.append(True);raise RuntimeError('synthetic injected audit failure')
        return row
    monkeypatch.setattr(AuditLogRepository,'create_audit_log',fail)
    name='Synthetic rollback '+uuid4().hex
    assert (await client.post('/constituencies/',headers=headers,json={'name':name,'region':'Synthetic'})).status_code==500
    assert injected==[True]
    with Session(owner) as s:
        assert s.scalar(text('SELECT count(*) FROM constituencies WHERE name=:n'),{'n':name})==0
        assert s.scalar(text("SELECT count(*) FROM audit_logs WHERE event_type='CONSTITUENCY_CREATED'"))==0
        assert AuditLogRepository(s).verify_chain()['valid']


@pytest.mark.asyncio
async def test_checkpoint_role_persists_export_and_offline_verifier_detects_tampering(users_env,tmp_path):
    client,headers,owner,api,actor,*_=users_env
    # Elevation is used only to establish a disposable test connection and SET ROLE.
    # All job statements execute as the actual restricted NOLOGIN group.
    url=make_url(os.environ['TEST_POSTGRES_URL']).set(drivername='postgresql',database=api.url.database).render_as_string(hide_password=False)
    key=Ed25519PrivateKey.generate();kid,pub=key_info(key)
    with psycopg.connect(url,autocommit=True,row_factory=dict_row) as conn:
        conn.execute('SET ROLE election_checkpoint_role')
        for t in ('audit_logs','audit_chain_state','audit_checkpoints'):
            for p in ('UPDATE','DELETE','TRUNCATE'):
                assert not conn.execute('SELECT has_table_privilege(current_user,%s,%s) AS ok',(t,p)).fetchone()['ok']
        assert not conn.execute("SELECT has_table_privilege(current_user,'users','SELECT') AS ok").fetchone()['ok']
        assert not conn.execute("SELECT has_table_privilege(current_user,'ballot_selections','SELECT') AS ok").fetchone()['ok']
        assert not conn.execute("SELECT has_function_privilege(current_user,'public.eop_audit_append(text,uuid,uuid,text,text)','EXECUTE') AS ok").fetchone()['ok']
        checkpoint(conn,key,tmp_path,expected_database=api.url.database)
        checkpoint(conn,key,tmp_path,expected_database=api.url.database)
    anchors=list(tmp_path.glob('anchor-*.json'));exports=list(tmp_path.glob('export-*.json'))
    assert len(anchors)==len(exports)==1
    anchor=json.loads(anchors[0].read_text());bundle=json.loads(exports[0].read_text());keys={kid:pub}
    assert verify_bundle(bundle,[anchor],keys)['unanchored_suffix']==0
    assert any(e['event_type']=='AUTH_LOGIN_SUCCEEDED' for e in bundle['entries'])
    for kind in ('modified','deleted','reordered','wrong_key','signature','missing_anchor','head'):
        b=copy.deepcopy(bundle);a=copy.deepcopy(anchor);k=dict(keys)
        if kind=='modified':b['entries'][0]['event_type']='FORGED'
        if kind=='deleted':b['entries'].pop()
        if kind=='reordered':
            b['entries'].reverse()
        if kind=='wrong_key':k={}
        if kind=='signature':a['signature']='A'*88
        if kind=='missing_anchor':b['checkpoints']=[]
        if kind=='head':b['state']['next_sequence']+=1
        with pytest.raises((ValueError,InvalidSignature)):verify_bundle(b,[a],k)
    response=await client.get('/audit/checkpoints/1/proof',headers=headers)
    assert response.status_code==200,response.text
    proof=response.json();assert verify_proof(proof,anchor,bundle['entries'],keys)
    proof['entry_hash']='0'*64
    with pytest.raises(ValueError):verify_proof(proof,anchor,bundle['entries'],keys)


def test_offline_legacy_hash_and_snapshot_digest():
    # Independent hand-built legacy entry and version-2 certification entry.
    from tools.audit_verifier import sha
    from tools.audit_checkpoint import key_info
    import base64
    actor=str(uuid4());election=str(uuid4())
    first={'id':str(uuid4()),'sequence_number':1,'event_type':'ADMIN_BOOTSTRAPPED','actor_id':None,'target_id':actor,'outcome':'success','ip_address':None,'previous_hash':None,'created_at':'2026-01-01T00:00:00.000000+00:00','hash_version':1,'details':None}
    first['entry_hash']=entry_hash(first)
    result={'election_id':election,'total_votes':0,'candidates':[]};blob=canonical(result,False).decode();digest=sha(blob.encode())
    second={**first,'id':str(uuid4()),'sequence_number':2,'event_type':'ELECTION_CERTIFIED','actor_id':actor,'target_id':election,'previous_hash':first['entry_hash'],'hash_version':2,'details':canonical({'snapshot_sha256':digest,'total_votes':0}).decode()};second['entry_hash']=entry_hash(second)
    entries=[first,second];key=Ed25519PrivateKey.generate();kid,pub=key_info(key)
    m={'version':1,'first_sequence':1,'last_sequence':2,'leaf_count':2,'root_hash':merkle(entries)}
    a={'manifest':m,'signature':base64.b64encode(key.sign(canonical(m))).decode(),'public_key':pub,'key_id':kid}
    s={'election_id':election,'snapshot_json':blob,'snapshot_sha256':digest,'created_by':actor,'total_votes':0,'audit_sequence':2}
    b={'format':'eop-audit-export-v1','entries':entries,'state':{'next_sequence':3,'latest_hash':second['entry_hash']},'checkpoints':[a],'snapshots':[s]}
    assert verify_bundle(b,[a],{kid:pub})['snapshots']==1
    s['snapshot_json']='{}'
    with pytest.raises(ValueError):verify_bundle(b,[a],{kid:pub})
