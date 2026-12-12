"""Declared authorization contracts and synthetic API execution matrix.
Every operation has explicit success, denied-role and scope outcomes; no 404-as-success shortcuts.
"""
import asyncio
import json
import os
import secrets
from pathlib import Path
from uuid import uuid4
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine
from app.core.security import create_access_token,get_password_hash
from app.core import rate_limit
from app.schemas.domain import BoothCreate
from app.database import get_ballot_db
from app.main import app
from app.services.audit_checkpoints import AuditCheckpointService,LocalEd25519Signer
from tests.integration.test_user_administration import users_env  # noqa: F401
from tests.integration.test_bootstrap_admin import bootstrap_database  # noqa: F401

MATRIX=json.loads(Path(__file__).with_name('authz_matrix.yaml').read_text(encoding='utf-8'))
ROLES=('Admin','Election_Officer','Polling_Officer','Candidate','Voter')


def test_all_openapi_operations_have_explicit_matrix_entries():
    paths=app.openapi()['paths']
    actual={method.upper()+' '+path for path,methods in paths.items() for method in methods if method in {'get','post','patch','delete','put'}}
    assert actual==set(MATRIX), {'missing': sorted(actual-set(MATRIX)), 'stale':sorted(set(MATRIX)-actual)}
    for key,entry in MATRIX.items():
        method,path=key.split(' ',1)
        assert set(entry['allow'])<=set(ROLES)
        assert set(entry['outside_denied'])<=set(entry['allow'])
        assert bool(paths[path][method.lower()].get('security',[]))==(not entry['public']),key
        assert entry['success'] in (200,201,204,410)


async def matrix_case(client,owner,admin,role,outside,method,path,password,digest,checkpoint):
    # All entities are synthetic and newly created per case. Direct SQL is test fixture setup,
    # never an application provisioning path. It ensures valid resources for role denials.
    ids={k:uuid4() for k in ('district','other','actor','voter_user','attester','staff','voter','pending','booth','candidate','election','event','verification')}
    target_scope=ids['other'] if outside else ids['district']
    role=role or 'Admin'
    role_scope=ids['district'] if role in ('Polling_Officer','Candidate') else None
    with owner.begin() as c:
        for k in ('district','other'):
            c.execute(text("INSERT INTO constituencies(id,name,region) VALUES (:id,:name,'Synthetic')"),{'id':ids[k],'name':'Matrix '+ids[k].hex})
        def user(k,r,scope=None):
            ident=ids[k]
            c.execute(text('INSERT INTO users(id,username,role,is_active,constituency_id,hashed_password,password_hash) VALUES (:id,:name,:role,true,:scope,:digest,:digest)'),{'id':ident,'name':'matrix-'+ident.hex,'role':r,'scope':scope,'digest':digest})
        user('actor',role,role_scope);user('voter_user','Voter');user('staff','Polling_Officer',target_scope);user('attester','Polling_Officer',target_scope)
        bound=ids['actor'] if role=='Voter' and not outside else ids['voter_user']
        c.execute(text("INSERT INTO voters(id,national_id,full_name,dob,constituency_id,status,user_id) VALUES (:id,:nid,'Synthetic','1990-01-01',:scope,'active',:user)"),{'id':ids['voter'],'nid':'SYN-'+ids['voter'].hex,'scope':target_scope,'user':bound})
        c.execute(text("INSERT INTO voters(id,national_id,full_name,dob,constituency_id,status) VALUES (:id,:nid,'Synthetic','1990-01-01',:scope,'pending_activation')"),{'id':ids['pending'],'nid':'SYN-'+ids['pending'].hex,'scope':target_scope})
        c.execute(text("INSERT INTO identity_verifications(id,voter_id,officer_id,method,reference) VALUES (:id,:v,:a,'IN_PERSON',:ref)"),{'id':ids['verification'],'v':ids['pending'],'a':ids['attester'],'ref':uuid4()})
        c.execute(text("INSERT INTO polling_booths(id,booth_code,location,capacity,constituency_id,status) VALUES (:id,:code,'Synthetic',10,:scope,'OPEN')"),{'id':ids['booth'],'code':'M-'+ids['booth'].hex[:16].upper(),'scope':target_scope})
        c.execute(text("INSERT INTO candidates(id,national_id,full_name,party,constituency_id) VALUES (:id,:nid,'Synthetic','Synthetic',:scope)"),{'id':ids['candidate'],'nid':'SYN-'+ids['candidate'].hex,'scope':target_scope})
        state='OPEN' if path=='/vote/cast' else 'CLOSED' if path.endswith('/results/final') or path.endswith('/results') and not outside else 'DRAFT'
        c.execute(text('INSERT INTO elections(id,name,status) VALUES (:id,:name,:state)'),{'id':ids['election'],'name':'Matrix '+ids['election'].hex,'state':state})
        if not (method=='POST' and path=='/elections/{election_id}/candidates'):
            c.execute(text("INSERT INTO election_candidates(election_id,candidate_id,constituency_id,status) VALUES (:e,:c,:scope,'REGISTERED')"),{'e':ids['election'],'c':ids['candidate'],'scope':target_scope})
        c.execute(text("INSERT INTO outbox_events(id,aggregate_type,aggregate_id,event_type,payload,status,attempts,delivery_generation) VALUES (:id,'test',:agg,'test.matrix','{}','FAILED',8,1)"),{'id':ids['event'],'agg':uuid4()})
    if path.endswith('/results/final') or path.endswith('/results') and not outside:
        r=await client.post(f"/elections/{ids['election']}/status",headers=admin,json={'status':'CERTIFIED'})
        assert r.status_code==200,r.text
    target_voter=ids['pending'] if path.endswith('/activation-approvals') else ids['voter']
    paths={'user_id':ids['staff'],'voter_id':target_voter,'constituency_id':target_scope,'booth_id':ids['booth'],'candidate_id':ids['candidate'],'election_id':ids['election'],'event_id':ids['event'],'sequence':checkpoint}
    url=path.format(**{k:str(v) for k,v in paths.items()})
    body=None; params=None; form=None
    if path=='/auth/login': form={'username':'matrix-'+ids['actor'].hex,'password':password}
    elif path in ('/auth/refresh','/auth/logout'):
        r=await client.post('/auth/login',data={'username':'matrix-'+ids['actor'].hex,'password':password})
        assert r.status_code==200,r.text
        body={'refresh_token':r.json()['refresh_token']}
    elif path=='/auth/activate':
        r=await client.post(f"/voters/{ids['pending']}/activation-approvals",headers=admin,json={'verification_id':str(ids['verification'])})
        assert r.status_code==201,r.text
        body={'code':r.json()['activation_code'],'username':'new-'+uuid4().hex,'password':password}
    elif path=='/users' and method=='POST': body={'username':'new-'+uuid4().hex,'role':'Election_Officer','password':password}
    elif path=='/users/me/password': body={'current_password':password,'new_password':secrets.token_urlsafe(24)}
    elif path.endswith('/password-reset'): body={'password':secrets.token_urlsafe(24)}
    elif path=='/users/{user_id}': body={'is_active':False}
    elif path=='/voters/': body={'national_id':'SYN-'+uuid4().hex,'full_name':'Synthetic','dob':'1990-01-01','constituency_id':str(target_scope)}
    elif path.endswith('/identity-verifications'): body={'method':'IN_PERSON','reference':str(uuid4()),'attested':True}
    elif path.endswith('/activation-approvals'): body={'verification_id':str(ids['verification'])}
    elif path=='/voters/{voter_id}/status': body={'status':'inactive'}
    elif path=='/constituencies/': body={'name':'Matrix '+uuid4().hex,'region':'Synthetic'}
    elif path=='/booths/': body={'booth_code':'M-'+uuid4().hex[:16].upper(),'location':'Synthetic','capacity':10,'constituency_id':str(target_scope)}
    elif path=='/booths/{booth_id}/status': body={'status':'CLOSED'}
    elif path=='/candidates/': body={'national_id':'SYN-'+uuid4().hex,'full_name':'Synthetic','party':'Synthetic','constituency_id':str(target_scope)}
    elif path=='/elections' and method=='POST': body={'name':'Matrix '+uuid4().hex,'status':'DRAFT'}
    elif path=='/elections/{election_id}/status': body={'status':'SCHEDULED'}
    elif path=='/elections/{election_id}/candidates' and method=='POST': body={'candidate_id':str(ids['candidate'])}
    elif path=='/outbox/requeue-failed': body={'max':1}
    elif path=='/vote/cast': body={**{k:str(paths[k]) for k in ('voter_id','candidate_id','booth_id','election_id')},'idempotency_key':uuid4().hex}
    if method=='POST' and path=='/booths/':
        BoothCreate.model_validate(body)  # Validate fixture; keep API schema unchanged.
    if method=='GET' and path in ('/booths','/voters','/candidates','/elections/{election_id}/candidates'):
        params={'constituency_id':str(target_scope)}
    return url,body,params,form,ids['actor']


@pytest.mark.asyncio
async def test_every_route_role_scope_and_anonymous_contract(users_env,monkeypatch):
    client,admin,owner,api,*_=users_env
    ballot=create_async_engine(make_url(os.environ['TEST_POSTGRES_BALLOT_ROLE_URL']).set(database=api.url.database),hide_parameters=True)
    audit_engine=create_async_engine(owner.url.set(drivername='postgresql+asyncpg'),hide_parameters=True)
    try:
        factory=async_sessionmaker(ballot,expire_on_commit=False)
        async def override():
            async with factory() as session: yield session
        monkeypatch.setitem(app.dependency_overrides,get_ballot_db,override)
        async with async_sessionmaker(audit_engine,expire_on_commit=False)() as s:
            cp=await AuditCheckpointService(s,signer=LocalEd25519Signer()).create_checkpoint()
            checkpoint=cp.first_sequence
        password=secrets.token_urlsafe(24); digest=await asyncio.to_thread(get_password_hash,password)
        completed=[]
        mismatches=[]
        for key,entry in MATRIX.items():
            method,path=key.split(' ',1)
            for role,outside in [(None,False)]+[(r,o) for r in ROLES for o in (False,True)]:
                # Per-case namespace is test-only; avoid a test harness producing artificial 429s.
                monkeypatch.setattr(rate_limit,'_test_namespace',uuid4().hex)
                url,body,params,form,actor=await matrix_case(client,owner,admin,role,outside,method,path,password,digest,checkpoint)
                headers={'Authorization':'Bearer '+create_access_token({'sub':str(actor)})} if role else {}
                kwargs={'data':form} if form else {'json':body} if body is not None else {}
                r=await client.request(method,url,headers=headers,params=params,**kwargs)
                expected=entry['success'] if entry['public'] else 401 if role is None else 403 if role not in entry['allow'] or outside and role in entry['outside_denied'] else entry['success']
                if r.status_code != expected:
                    # Avoid emitting response bodies (public auth cases may contain tokens).
                    mismatches.append((key,role,outside,expected,r.status_code))
                completed.append((key,role,outside))
        assert len(completed)==11*len(MATRIX)
        assert not mismatches, f"Authorization status mismatches ({len(mismatches)}/{len(completed)}): {mismatches!r}"
    finally:
        await ballot.dispose(); await audit_engine.dispose()
