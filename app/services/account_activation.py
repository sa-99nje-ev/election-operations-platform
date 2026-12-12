"""Local synthetic demonstration only; no independent real-world identity proofing."""
import asyncio
import base64
import hashlib
import re
import secrets
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.error_handlers import sqlstate
from app.core.security import get_password_hash
from app.models.user import User
from app.models.voter import Voter
from app.repositories.audit_log_repository import AuditLogRepository
from app.utils.authorization import authorize_action
from app.utils.exceptions import InvalidActivationError, ActivationConflictError, VoterNotFoundError

TRUST_MODEL = 'demonstration-dual-control'


def code_digest(code: str) -> str:
    return hashlib.sha256(code.encode('ascii')).hexdigest()


async def audit(session, event, actor, target):
    await session.run_sync(lambda sync: AuditLogRepository(sync).create_audit_log(event, actor, target, 'success'))


class DualControlDemonstrationVerifier:
    """Two authorized human attestations in the local demo, not document validation."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def approve_activation(self, voter_id: UUID, verification_id: UUID, approver: User):
        session = self.session
        voter = await session.get(Voter, voter_id)
        if voter is None:
            raise VoterNotFoundError('Voter not found')
        authorize_action(approver, 'voter.activation.approve', voter.constituency_id)
        code = base64.b32encode(secrets.token_bytes(20)).decode('ascii')
        try:
            result = (await session.execute(text('SELECT * FROM public.approve_demo_activation(:voter,:verification,:approver,:digest,:id)'),
                {'voter': voter_id, 'verification': verification_id, 'approver': approver.id,
                 'digest': code_digest(code), 'id': uuid4()})).one()
        except DBAPIError as exc:
            if sqlstate(exc) == 'P0001':
                raise ActivationConflictError('Activation approval unavailable') from None
            raise
        if result.expired_activation_id is not None:
            await audit(session, 'VOTER_ACTIVATION_EXPIRED', approver.id, result.expired_activation_id)
        await audit(session, 'VOTER_ACTIVATION_APPROVED', approver.id, result.activation_id)
        response = {'activation_id': result.activation_id, 'activation_code': code,
                    'expires_at': result.expires_at, 'trust_model': TRUST_MODEL}
        await session.commit()
        return response

    async def activate(self, code: str, username: str, password: str):
        # Format-invalid and well-formed unknown/expired/used codes share the same
        # public error. The password is never passed to PostgreSQL in plaintext.
        if not re.fullmatch(r'[A-Z2-7]{32}', code):
            raise InvalidActivationError('Invalid activation')
        digest = code_digest(code)
        password_hash = await asyncio.to_thread(get_password_hash, password)
        row = (await self.session.execute(text('SELECT * FROM public.consume_demo_activation(:digest,:username,:password_hash,:id)'),
            {'digest': digest, 'username': username.lower(), 'password_hash': password_hash, 'id': uuid4()})).one_or_none()
        if row is None:
            raise InvalidActivationError('Invalid activation')
        await audit(self.session, 'VOTER_ACCOUNT_ACTIVATED', row.user_id, row.voter_id)
        result = {'user_id': row.user_id, 'voter_id': row.voter_id, 'trust_model': TRUST_MODEL}
        await self.session.commit()
        return result
