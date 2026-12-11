from datetime import date
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy.exc import DataError, IntegrityError, OperationalError, TimeoutError

from app.core.error_handlers import RULES, register_error_handlers
from app.routers.vote import VoteRequest
from app.schemas.domain import BoothCreate, CandidateCreate, ConstituencyCreate, VoterCreate
from app.services.voter_service import validate_voter_transition
from app.utils import exceptions as domain


@pytest.mark.asyncio
async def test_domain_error_contract_all_classes():
    app = FastAPI()
    register_error_handlers(app)
    exceptions = {cls.__name__: cls for classes, _, _, _ in RULES for cls in classes}

    @app.get('/error/{name}')
    async def fail(name: str):
        raise exceptions[name]('PRIVATE identifier', {'private': 'PRIVATE'})

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        for classes, status, code, _ in RULES:
            for cls in classes:
                response = await client.get('/error/' + cls.__name__)
                assert response.status_code == status
                assert response.json()['error_code'] == code
                assert 'PRIVATE' not in response.text
                assert UUID(response.json()['request_id'])
                assert response.headers['x-request-id'] == response.json()['request_id']


@pytest.mark.asyncio
async def test_db_error_contract_redacts_and_retries():
    app = FastAPI()
    register_error_handlers(app)

    class DriverError(Exception):
        def __init__(self, state):
            self.sqlstate = state
            super().__init__('PRIVATE SQL')

    errors = [
        (IntegrityError('PRIVATE SQL', {}, DriverError('23505')), 409, 'conflict'),
        (DataError('PRIVATE SQL', {}, DriverError('22001')), 422, 'invalid_value'),
        *[(OperationalError('PRIVATE SQL', {}, DriverError(state)), 503, 'busy_retry')
          for state in ('55P03', '40001', '40P01')],
        (TimeoutError('PRIVATE SQL'), 503, 'busy_retry'),
        (OperationalError('PRIVATE SQL', {}, DriverError('08006')), 500, 'internal_error'),
    ]

    @app.get('/error/{index}')
    async def fail(index: int):
        raise errors[index][0]

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        for index, (_, status, code) in enumerate(errors):
            response = await client.get(f'/error/{index}')
            assert response.status_code == status
            assert response.json()['error_code'] == code
            assert 'PRIVATE' not in response.text
            if status == 503:
                assert response.headers['retry-after'] == '1'


@pytest.mark.asyncio
async def test_http_and_validation_error_contract():
    app = FastAPI()
    register_error_handlers(app)

    @app.post('/vote')
    async def accept(payload: VoteRequest):
        raise HTTPException(403, 'PRIVATE')

    payload = {name: str(uuid4()) for name in ('voter_id', 'candidate_id', 'booth_id', 'election_id', 'idempotency_key')}
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        denied = await client.post('/vote', json=payload)
        assert denied.status_code == 403 and denied.json()['error_code'] == 'forbidden'
        assert 'PRIVATE' not in denied.text
        payload.pop('election_id')
        invalid = await client.post('/vote', json=payload)
        assert invalid.status_code == 422 and invalid.json()['error_code'] == 'validation_failed'
        assert payload['voter_id'] not in invalid.text


def test_vote_required_fields_and_extra():
    fields = {name: str(uuid4()) for name in ('voter_id', 'candidate_id', 'booth_id', 'election_id', 'idempotency_key')}
    assert set(VoteRequest.model_json_schema()['required']) == set(fields)
    VoteRequest.model_validate(fields)
    assert VoteRequest.model_validate({**fields, "idempotency_key": " old-key "}).idempotency_key == " old-key "
    for key in fields:
        with pytest.raises(ValidationError):
            VoteRequest.model_validate({k: v for k, v in fields.items() if k != key})
    with pytest.raises(ValidationError):
        VoteRequest.model_validate({**fields, 'unexpected': True})


def test_write_schemas_enforce_actual_column_lengths_and_status_ownership():
    district = uuid4()
    voter = {'national_id': 'SYN-001', 'full_name': 'Synthetic', 'dob': date(1990, 1, 1), 'constituency_id': district}
    candidate = {'national_id': 'SYN-002', 'full_name': 'Synthetic', 'party': 'Synthetic', 'constituency_id': district}
    booth = {'booth_code': 'SYN-001', 'location': 'Synthetic', 'capacity': 100, 'constituency_id': district}
    for model, valid, changes in [
        (VoterCreate, voter, [{'status': 'active'}, {'full_name': 'x' * 101}, {'national_id': 'bad id'}, {'national_id': 'a' * 51}]),
        (CandidateCreate, candidate, [{'party': 'x' * 101}, {'full_name': 'x' * 101}, {'national_id': 'x' * 51}]),
        (BoothCreate, booth, [{'status': 'OPEN'}, {'capacity': 0}, {'capacity': 10001}, {'capacity': '100'}, {'booth_code': 'lowercase'}, {'location': 'x' * 256}]),
        (ConstituencyCreate, {'name': 'Synthetic', 'region': 'Synthetic'}, [{'name': 'x' * 101}, {'region': 'x' * 101}]),
    ]:
        model.model_validate(valid)
        for change in changes:
            with pytest.raises(ValidationError):
                model.model_validate({**valid, **change})


def test_voter_transition_table_exhaustive():
    allowed = {('active', 'suspended'), ('suspended', 'active'), ('active', 'inactive'), ('suspended', 'inactive')}
    for current in ('active', 'inactive', 'suspended', 'pending_activation'):
        for requested in ('active', 'inactive', 'suspended'):
            if (current, requested) in allowed:
                validate_voter_transition(current, requested)
            else:
                with pytest.raises(domain.InvalidTransitionError):
                    validate_voter_transition(current, requested)
