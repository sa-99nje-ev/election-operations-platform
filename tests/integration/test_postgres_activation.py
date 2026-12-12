"""M07 acceptance tests: only generated synthetic identities in guarded disposable databases."""
import asyncio
import base64
import hashlib
import secrets
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.security import create_access_token, verify_password
from app.repositories.audit_log_repository import AuditLogRepository
from tests.integration.test_bootstrap_admin import bootstrap_database  # noqa: F401
from tests.integration.test_user_administration import users_env  # noqa: F401


def bearer(ident):
    return {'Authorization': 'Bearer ' + create_access_token({'sub': str(ident)})}


def synthetic_code():
    return base64.b32encode(secrets.token_bytes(20)).decode('ascii')


async def register(env, *, district=None):
    client, admin, owner, _, _, own, _, _ = env
    district = district or own
    response = await client.post('/voters/', headers=admin, json={
        'national_id': 'SYN-' + uuid4().hex, 'full_name': 'Synthetic fixture',
        'dob': '1990-01-01', 'constituency_id': str(district)})
    assert response.status_code == 201, response.text
    assert response.json()['status'] == 'pending_activation'
    return UUID(response.json()['id'])


def officer(env, role='Polling_Officer', district=None):
    _, _, owner, _, _, own, _, _ = env
    ident = uuid4()
    scope = (district or own) if role == 'Polling_Officer' else None
    with owner.begin() as conn:
        conn.execute(text('INSERT INTO users (id,username,role,is_active,constituency_id) VALUES (:id,:name,:role,true,:scope)'),
            {'id': ident, 'name': 'synthetic-' + ident.hex, 'role': role, 'scope': scope})
    return bearer(ident)


async def attest(client, voter, headers):
    response = await client.post(f'/voters/{voter}/identity-verifications', headers=headers,
        json={'method': 'IN_PERSON', 'reference': str(uuid4()), 'attested': True})
    assert response.status_code == 201, response.text
    assert response.json()['activation'] == 'approval_required'
    assert response.json()['trust_model'] == 'demonstration-dual-control'
    return response.json()['verification_id']


async def approve(client, voter, verification, headers):
    return await client.post(f'/voters/{voter}/activation-approvals', headers=headers,
        json={'verification_id': verification})


async def prepared(env):
    client, admin, *_ = env
    voter = await register(env)
    verifier = officer(env)
    verification = await attest(client, voter, verifier)
    approved = await approve(client, voter, verification, admin)
    assert approved.status_code == 201, approved.text
    body = approved.json()
    assert set(body) == {'activation_id', 'activation_code', 'expires_at', 'trust_model'}
    assert body['trust_model'] == 'demonstration-dual-control'
    assert len(body['activation_code']) == 32 and len(base64.b32decode(body['activation_code'])) == 20
    return voter, body, verifier


def request(code):
    return {'code': code, 'username': 'demo-' + uuid4().hex, 'password': secrets.token_urlsafe(24)}


@pytest.mark.asyncio
async def test_approval_dual_control_scope_and_status(users_env):
    client, admin, owner, _, _, own, other, _ = users_env
    voter = await register(users_env)
    approval_officer = officer(users_env, 'Election_Officer')
    verifier = officer(users_env)
    wrong_scope = officer(users_env, district=other)
    payload = {'method': 'IN_PERSON', 'reference': str(uuid4()), 'attested': True}
    assert (await client.post(f'/voters/{voter}/identity-verifications', headers=wrong_scope, json=payload)).status_code == 403
    own_attestation = await attest(client, voter, approval_officer)
    assert (await approve(client, voter, own_attestation, approval_officer)).status_code == 409
    assert (await approve(client, voter, own_attestation, verifier)).status_code == 403
    assert (await approve(client, voter, own_attestation, {})).status_code == 401
    assert (await approve(client, voter, str(uuid4()), admin)).status_code == 409
    second = await register(users_env)
    assert (await approve(client, second, own_attestation, admin)).status_code == 409
    assert (await client.patch(f'/voters/{voter}/status', headers=admin, json={'status':'active'})).status_code == 409
    with owner.connect() as conn:
        assert conn.scalar(text('SELECT count(*) FROM account_activations')) == 0
        assert conn.scalar(text('SELECT user_id FROM voters WHERE id=:id'), {'id': voter}) is None


@pytest.mark.asyncio
async def test_concurrent_approval_only_one_pending(users_env):
    client, admin, owner, *_ = users_env
    voter = await register(users_env)
    verification = await attest(client, voter, officer(users_env))
    results = await asyncio.gather(*(approve(client, voter, verification, admin) for _ in range(3)))
    assert sorted(r.status_code for r in results) == [201, 409, 409]
    with owner.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM account_activations WHERE status='PENDING'")) == 1
        assert conn.scalar(text("SELECT count(*) FROM audit_logs WHERE event_type='VOTER_ACTIVATION_APPROVED'")) == 1


@pytest.mark.asyncio
async def test_single_use_concurrent_activation_login_and_audit(users_env, caplog):
    client, admin, owner, *_ = users_env
    voter, approval, _ = await prepared(users_env)
    payload = request(approval['activation_code'])
    replies = await asyncio.gather(*(client.post('/auth/activate', json=payload) for _ in range(3)))
    assert sorted(r.status_code for r in replies) == [201, 400, 400]
    body = next(r.json() for r in replies if r.status_code == 201)
    assert body['voter_id'] == str(voter) and body['trust_model'] == 'demonstration-dual-control'
    user = UUID(body['user_id'])
    for reply in replies:
        assert payload['code'] not in reply.text and payload['password'] not in reply.text
        if reply.status_code == 400:
            assert reply.json()['error_code'] == 'invalid_activation'
    assert payload['code'] not in caplog.text and payload['password'] not in caplog.text
    with Session(owner) as session:
        stored = session.execute(text('SELECT code_hash,status,consumed_user_id,consumed_at FROM account_activations')).one()
        assert stored.code_hash == hashlib.sha256(payload['code'].encode('ascii')).hexdigest()
        assert stored.status == 'CONSUMED' and stored.consumed_user_id == user and stored.consumed_at is not None
        linked = session.execute(text('SELECT user_id,status FROM voters WHERE id=:id'), {'id': voter}).one()
        assert tuple(linked) == (user, 'active')
        account = session.execute(text('SELECT role,hashed_password,password_hash,must_change_password FROM users WHERE id=:id'), {'id': user}).one()
        assert account.role == 'Voter' and account.hashed_password == account.password_hash and account.hashed_password.startswith('$argon2id$')
        assert verify_password(payload['password'], account.hashed_password) and not account.must_change_password
        events = session.execute(text("SELECT event_type FROM audit_logs WHERE event_type LIKE 'VOTER_%' ORDER BY sequence_number")).scalars().all()
        assert events == ['VOTER_REGISTERED','VOTER_IDENTITY_ATTESTED','VOTER_ACTIVATION_APPROVED','VOTER_ACCOUNT_ACTIVATED']
        assert AuditLogRepository(session).verify_chain()['valid']
    login = await client.post('/auth/login', data={'username': payload['username'], 'password': payload['password']})
    assert login.status_code == 200
    headers = {'Authorization': 'Bearer ' + login.json()['access_token']}
    own = await client.get(f'/voters/{voter}', headers=headers)
    assert own.status_code == 200 and own.json()['national_id'].startswith('XXXX')
    assert (await client.get('/users', headers=headers)).status_code == 403
    assert (await client.post('/auth/activate', json=payload)).status_code == 400


@pytest.mark.asyncio
async def test_expiry_uniform_rejection_and_new_attestation(users_env):
    client, admin, owner, *_ = users_env
    voter, approval, verifier = await prepared(users_env)
    with owner.begin() as conn:
        before = conn.scalar(text('SELECT count(*) FROM users'))
        conn.execute(text("UPDATE account_activations SET created_at=clock_timestamp()-interval '2 days', expires_at=clock_timestamp()-interval '1 day'"))
        old_verification = conn.scalar(text('SELECT verification_id FROM account_activations'))
    payload = request(approval['activation_code'])
    expired = await client.post('/auth/activate', json=payload)
    unknown = await client.post('/auth/activate', json={**payload, 'code': synthetic_code()})
    assert expired.status_code == unknown.status_code == 400
    assert {k:expired.json()[k] for k in ('error_code','detail')} == {k:unknown.json()[k] for k in ('error_code','detail')}
    with owner.connect() as conn:
        assert conn.scalar(text('SELECT count(*) FROM users')) == before
    assert (await approve(client, voter, str(old_verification), admin)).status_code == 409
    verification = await attest(client, voter, verifier)
    renewed = await approve(client, voter, verification, admin)
    assert renewed.status_code == 201
    with owner.connect() as conn:
        assert dict(conn.execute(text('SELECT status,count(*) FROM account_activations GROUP BY status')).all()) == {'EXPIRED':1,'PENDING':1}
        assert conn.scalar(text("SELECT count(*) FROM audit_logs WHERE event_type='VOTER_ACTIVATION_EXPIRED'")) == 1
    assert (await client.post('/auth/activate', json=payload)).status_code == 400
    assert (await client.post('/auth/activate', json={**payload, 'code': renewed.json()['activation_code']})).status_code == 201


@pytest.mark.asyncio
async def test_duplicate_username_does_not_consume_code(users_env):
    client, _, owner, *_ = users_env
    voter, approval, _ = await prepared(users_env)
    payload = request(approval['activation_code'])
    assert (await client.post('/auth/activate', json={**payload,'username':'ADMIN-TEST'})).status_code == 409
    with owner.connect() as conn:
        assert conn.scalar(text('SELECT status FROM account_activations')) == 'PENDING'
        assert conn.scalar(text('SELECT user_id FROM voters WHERE id=:id'), {'id': voter}) is None
    assert (await client.post('/auth/activate', json=payload)).status_code == 201


@pytest.mark.asyncio
async def test_activation_audit_failure_is_atomic(users_env, monkeypatch):
    client, _, owner, *_ = users_env
    voter, approval, _ = await prepared(users_env)
    payload = request(approval['activation_code'])
    original = AuditLogRepository.create_audit_log
    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('synthetic audit failure')
    with monkeypatch.context() as patch:
        patch.setattr(AuditLogRepository, 'create_audit_log', fail)
        assert (await client.post('/auth/activate', json=payload)).status_code == 500
    with Session(owner) as session:
        assert session.scalar(text('SELECT status FROM account_activations')) == 'PENDING'
        assert session.scalar(text('SELECT user_id FROM voters WHERE id=:id'), {'id': voter}) is None
        assert session.scalar(text('SELECT count(*) FROM users WHERE username=:name'), {'name':payload['username']}) == 0
        assert AuditLogRepository(session).verify_chain()['valid']
    assert (await client.post('/auth/activate', json=payload)).status_code == 201


@pytest.mark.asyncio
async def test_activation_privileges_no_direct_binding_or_hash_read(users_env):
    client, admin, owner, api, admin_id, *_ = users_env
    voter = await register(users_env)
    async with api.connect() as conn:
        for query in ("SELECT code_hash FROM account_activations", "UPDATE voters SET user_id=:admin WHERE id=:id", "UPDATE voters SET status='active' WHERE id=:id"):
            with pytest.raises(DBAPIError):
                await conn.execute(text(query), {'admin':admin_id,'id':voter})
            await conn.rollback()
        assert await conn.scalar(text("SELECT has_function_privilege(current_user,'public.consume_demo_activation(text,text,text,uuid)','EXECUTE')"))
    with owner.connect() as conn:
        for role in ('election_ballot_role','election_worker_role','election_dashboard_role','election_dispatcher_role'):
            assert not conn.scalar(text("SELECT has_function_privilege(:role,'public.consume_demo_activation(text,text,text,uuid)','EXECUTE')"), {'role':role})
            assert not conn.scalar(text("SELECT has_function_privilege(:role,'public.approve_demo_activation(uuid,uuid,uuid,text,uuid)','EXECUTE')"), {'role':role})
        assert conn.scalar(text('SELECT user_id FROM voters WHERE id=:id'), {'id':voter}) is None


def test_m07_roundtrip_and_pending_downgrade_guard(monkeypatch):
    from alembic import command
    from tests.integration.test_postgres_migrations import phase2b_schema
    with phase2b_schema(monkeypatch) as (engine, schema, config):
        command.upgrade(config, 'head')
        command.downgrade(config, 'e5f08a7b9c43')
        command.upgrade(config, 'head')
        district, voter = uuid4(), uuid4()
        with engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            conn.execute(text("INSERT INTO constituencies(id,name,region) VALUES (:id,'Synthetic','Test')"), {'id': district})
            conn.execute(text("INSERT INTO voters(id,national_id,full_name,dob,constituency_id,status) VALUES (:id,'SYN-M07','Synthetic','1990-01-01',:district,'pending_activation')"), {'id':voter,'district':district})
        with pytest.raises(RuntimeError, match='Activation downgrade blocked'):
            command.downgrade(config, 'e5f08a7b9c43')
        with engine.connect() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            assert conn.scalar(text('SELECT version_num FROM alembic_version')) == 'f6a07b8c9d54'
            assert conn.scalar(text('SELECT status FROM voters')) == 'pending_activation'
