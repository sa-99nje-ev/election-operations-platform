import asyncio
from types import SimpleNamespace

import pytest
import schemathesis
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from app.main import app
from app.services.election_service import ElectionService
from app.utils.enums import ElectionStatus
from app.utils.exceptions import InvalidTransitionError


@given(
    current=st.sampled_from([status.value for status in ElectionStatus]),
    requested=st.sampled_from([status.value for status in ElectionStatus]),
)
@settings(max_examples=25, derandomize=True, deadline=None)
def test_lifecycle_rejects_disallowed_transitions(current, requested):
    if requested in ElectionService._allowed_transitions()[current]:
        ElectionService.validate_transition(current,requested)
    else:
        with pytest.raises(InvalidTransitionError):
            ElectionService.validate_transition(current,requested)


schema = schemathesis.openapi.from_dict(app.openapi())
vote_operation = schema["/vote/cast"]["post"]


@given(case=vote_operation.as_strategy())
@settings(max_examples=8, derandomize=True, deadline=None)
def test_generated_vote_requests_without_auth_are_rejected(case):
    client = TestClient(app)
    kwargs = case.as_transport_kwargs()
    kwargs.pop("cookies", None)
    try:
        response = client.request(**kwargs)
        assert response.status_code in (401, 422)
    finally:
        client.close()
