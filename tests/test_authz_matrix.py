"""Fail closed on undeclared API routes. Tests the denied role/path combinations."""
import json
from pathlib import Path
from uuid import uuid4
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
from app.core.security import create_access_token
from app.database import get_ballot_db
from app.main import app
from tests.integration.test_user_administration import users_env  # noqa: F401
from tests.integration.test_bootstrap_admin import bootstrap_database  # noqa: F401

MATRIX=json.loads(Path(__file__).with_name('authz_matrix.yaml').read_text(encoding='utf-8'))
ROLES={'Admin','Election_Officer','Polling_Officer','Candidate','Voter'}


def test_all_openapi_operations_have_explicit_matrix_entries():
    paths=app.openapi()['paths']
    actual={method.upper()+' '+path for path,methods in paths.items() for method in methods if method in {'get','post','patch','delete','put'}}
    assert actual==set(MATRIX), {'missing': sorted(actual-set(MATRIX)), 'stale':sorted(set(MATRIX)-actual)}
    for key, entry in MATRIX.items():
        method,path=key.split(' ',1)
        assert set(entry['allow'])<=ROLES
        security=paths[path][method.lower()].get('security',[])
        assert bool(security)==(not entry['public']),key


@pytest.mark.asyncio
async def test_route_matrix_denied_roles_and_anonymous(users_env,monkeypatch):
    client,admin,owner,api,admin_id,district,other,voter_user=users_env
    accounts={'Admin':admin_id,'Voter':voter_user}
    voter_id=uuid4()
    with owner.begin() as c:
        c.execute(text("INSERT INTO voters(id,national_id,full_name,dob,constituency_id,status,user_id) VALUES (:id,:nid,'Synthetic','1990-01-01',:district,'active',:user)"),{'id':voter_id,'nid':'SYN-'+voter_id.hex,'district':district,'user':voter_user})
        for role in ('Election_Officer','Polling_Officer','Candidate'):
            ident=uuid4()
            accounts[role]=ident
            c.execute(text('INSERT INTO users(id,username,role,is_active,constituency_id) VALUES (:id,:name,:role,true,:scope)'),{'id':ident,'name':'matrix-'+ident.hex,'role':role,'scope':None if role=='Election_Officer' else district})
    factory=async_sessionmaker(api,expire_on_commit=False)
    async def ballot():
        # Denied roles only: never invoke ballot acceptance with API database privileges.
        async with factory() as session:
            yield session
    monkeypatch.setitem(app.dependency_overrides,get_ballot_db,ballot)
    paths={k:str(v) for k,v in dict(voter_id=voter_id,user_id=accounts['Polling_Officer'],constituency_id=district,booth_id=uuid4(),candidate_id=uuid4(),election_id=uuid4(),event_id=uuid4(),sequence=1).items()}
    def body(path):
        if path=='/users': return {'username':'matrix-denied','role':'Election_Officer','password':'synthetic-test-passphrase'}
        if path=='/users/me/password': return {'current_password':'old','new_password':'synthetic-test-passphrase'}
        if path.endswith('/password-reset'): return {'password':'synthetic-test-passphrase'}
        if path=='/users/{user_id}': return {'is_active':False}
        if path=='/voters/': return {'national_id':'MATRIX-TEST','full_name':'Synthetic','dob':'1990-01-01','constituency_id':str(district)}
        if path.endswith('/identity-verifications'): return {'method':'IN_PERSON','reference':str(uuid4()),'attested':True}
        if path.endswith('/activation-approvals'): return {'verification_id':str(uuid4())}
        if path=='/voters/{voter_id}/status': return {'status':'inactive'}
        if path=='/constituencies/': return {'name':'Synthetic','region':'Test'}
        if path=='/booths/': return {'booth_code':'MATRIX-TEST','location':'Test','capacity':10,'constituency_id':str(district)}
        if path=='/booths/{booth_id}/status': return {'status':'CLOSED'}
        if path=='/candidates/': return {'national_id':'MATRIX-TEST','full_name':'Synthetic','party':'Synthetic','constituency_id':str(district)}
        if path=='/elections': return {'name':'Synthetic','status':'DRAFT'}
        if path=='/elections/{election_id}/status': return {'status':'CLOSED'}
        if path=='/outbox/requeue-failed': return {'max':1}
        if path=='/vote/cast': return {**{k:paths[k] for k in ('voter_id','candidate_id','booth_id','election_id')},'idempotency_key':uuid4().hex}
        return None
    for key, entry in MATRIX.items():
        if entry['public']: continue
        method,path=key.split(' ',1)
        url=path.format(**paths)
        payload=body(path) if method!='GET' else None
        r=await client.request(method,url,json=payload)
        assert r.status_code==401,(key,'anonymous',r.status_code,r.text)
        for role in ROLES-set(entry['allow']):
            headers={'Authorization':'Bearer '+create_access_token({'sub':str(accounts[role])})}
            r=await client.request(method,url,json=payload,headers=headers)
            assert r.status_code==403,(key,role,r.status_code,r.text)
