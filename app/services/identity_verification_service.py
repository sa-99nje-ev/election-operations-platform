from typing import Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.identity_verification import IdentityVerification
from app.models.user import User
from app.models.voter import Voter
from app.repositories.audit_log_repository import AuditLogRepository
from app.utils.authorization import authorize_action
from app.utils.exceptions import VoterNotFoundError


class IndependentIdentityBindingVerifier(Protocol):
    """Future approved verifier must independently bind an activation to a voter."""

    async def verify(self, voter_id: UUID, evidence: bytes) -> bool: ...


async def attest_in_person(session: AsyncSession, voter_id: UUID, reference: UUID, actor: User) -> IdentityVerification:
    voter = (await session.execute(select(Voter).where(Voter.id == voter_id).with_for_update())).scalar_one_or_none()
    if voter is None:
        raise VoterNotFoundError("Voter not found")
    authorize_action(actor, "voter.identity.verify", voter.constituency_id)
    verification = IdentityVerification(voter_id=voter.id, officer_id=actor.id, method="IN_PERSON", reference=reference)
    session.add(verification)
    await session.flush()
    await session.run_sync(
        lambda sync_session: AuditLogRepository(sync_session).create_audit_log(
            "VOTER_IDENTITY_ATTESTED", actor.id, verification.id, "success"
        )
    )
    await session.commit()
    return verification
