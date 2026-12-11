import uuid
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_current_user
from app.database import get_db
from app.main import app


@pytest.mark.asyncio
@pytest.mark.parametrize('role,privileged', [('VOTER', False), ('CANDIDATE', False), ('POLLING_OFFICER', False), ('ADMIN', True), ('ELECTION_OFFICER', True)])
async def test_candidate_response_keys(role, privileged):
    district, user_id, candidate_id = (uuid.uuid4() for _ in range(3))
    candidate = SimpleNamespace(id=candidate_id, full_name='Synthetic Candidate', party='Synthetic', constituency_id=district, national_id='SYNTHETIC-ID-1234', user_id=user_id)
    actor = SimpleNamespace(id=user_id, role=role, constituency_id=district)
    session = SimpleNamespace(get=AsyncMock(return_value=candidate))
    app.dependency_overrides[get_current_user] = lambda: actor
    app.dependency_overrides[get_db] = lambda: session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get(f'/candidates/{candidate_id}')
        assert response.status_code == 200, response.text
        fields = {'id', 'full_name', 'party', 'constituency_id'}
        assert set(response.json()) == (fields | {'national_id', 'user_id'} if privileged else fields)
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
@pytest.mark.parametrize('role,owner,expected', [('VOTER', True, 200), ('VOTER', False, 403), ('ADMIN', False, 200)])
async def test_voter_self_identifier_mask(role, owner, expected):
    uid, district, voter_id = (uuid.uuid4() for _ in range(3))
    voter = SimpleNamespace(id=voter_id, user_id=uid if owner else uuid.uuid4(), full_name='Synthetic Voter', national_id='SYNTHETIC-1234', dob=date(2000, 1, 1), constituency_id=district, status='active')
    actor = SimpleNamespace(id=uid, role=role, constituency_id=district)
    app.dependency_overrides[get_current_user] = lambda: actor
    app.dependency_overrides[get_db] = lambda: SimpleNamespace(get=AsyncMock(return_value=voter))
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get(f'/voters/{voter_id}')
        assert response.status_code == expected, response.text
        if expected == 200:
            assert response.json()['national_id'] == ('XXXXXXXXXX1234' if role == 'VOTER' else voter.national_id)
        assert voter.national_id == 'SYNTHETIC-1234'
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_db, None)


def test_openapi_declares_candidate_models():
    schemas = app.openapi()['components']['schemas']
    assert 'CandidatePublic' in schemas and 'CandidateAdmin' in schemas
    assert 'national_id' not in schemas['CandidatePublic']['properties']
