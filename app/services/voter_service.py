"""
Voter management service handling registration, lookups, and eligibility verification.
"""

import uuid
from datetime import date
from typing import Optional, List, Dict, Any
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import SQLAlchemyError

from app.models.voter import Voter
from app.models.user import User
from app.services.audit_events import append_event
from app.repositories.voter_repository import VoterRepository
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.constituency_repository import ConstituencyRepository
from app.utils.enums import VoterStatus
from app.utils.authorization import authorize_action
from app.utils.exceptions import (
    VoterNotFoundError,
    DuplicateVoterError,
    ConstituencyNotFoundError,
    DatabaseError,
    ValidationError,
    InvalidTransitionError,
    InvalidNationalIdError,
    InvalidDateError,
)


VOTER_TRANSITIONS = {
    "active": frozenset({"suspended", "inactive"}),
    "suspended": frozenset({"active", "inactive"}),
    "inactive": frozenset(),
    "pending_activation": frozenset(),
}


def validate_voter_transition(current: str, requested: str) -> None:
    if requested not in VOTER_TRANSITIONS.get(current, frozenset()):
        raise InvalidTransitionError("Voter status transition is not allowed")


class VoterService:
    """Business service for voter registration and management."""

    def __init__(self, session: AsyncSession, voter_repo: VoterRepository, constituency_repo: ConstituencyRepository):
        self.session = session
        self.voter_repo = voter_repo
        self.constituency_repo = constituency_repo

    async def register_voter(
        self,
        payload,
        actor: User,
    ) -> Voter:
        """Register a new voter after verifying uniqueness and constituency existence."""
        authorize_action(actor, "voter.register", payload.constituency_id)
        national_id = payload.national_id
        constituency_id = payload.constituency_id

        if not national_id or len(national_id) < 4:
            raise InvalidNationalIdError("National ID is required and must be at least 4 characters")

        if await self.voter_repo.get_by_national_id(national_id):
            raise DuplicateVoterError(
                f"National ID '{national_id}' is already registered", {"national_id": national_id}
            )

        constituency = await self.constituency_repo.get_by_id(constituency_id)
        if not constituency:
            raise ConstituencyNotFoundError(
                f"Constituency '{constituency_id}' not found", {"constituency_id": str(constituency_id)}
            )

        voter = Voter(
            national_id=national_id,
            full_name=payload.full_name,
            dob=payload.dob,
            constituency_id=constituency_id,
            status=VoterStatus.PENDING_ACTIVATION.value,
        )
        self.session.add(voter)
        await self.session.flush()
        await self.session.run_sync(lambda sync: AuditLogRepository(sync).create_audit_log(
            "VOTER_REGISTERED", actor.id, voter.id, "success"))
        await self.session.commit()
        return voter

    async def update_voter_status(self, voter_id: uuid.UUID, new_status: str, actor: User) -> Voter:
        voter = await self.voter_repo.get_by_id_for_update(voter_id)
        if voter is None:
            raise VoterNotFoundError(f"Voter '{voter_id}' not found")
        authorize_action(actor, "voter.status", voter.constituency_id)
        if new_status not in {item.value for item in VoterStatus}:
            raise ValidationError(f"Invalid status: {new_status}")
        validate_voter_transition(voter.status, new_status)
        voter.status = new_status
        await append_event(self.session,"VOTER_STATUS_CHANGED",actor.id,voter.id)
        await self.session.commit()
        return voter
