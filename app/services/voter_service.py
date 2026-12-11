"""
Voter management service handling registration, lookups, and eligibility verification.
"""

import uuid
from datetime import date
from typing import Optional, List, Dict, Any
from sqlalchemy.orm import Session
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import SQLAlchemyError

from app.models.voter import Voter
from app.models.user import User
from app.repositories.voter_repository import VoterRepository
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

    def __init__(self, session: Session, voter_repo: VoterRepository, constituency_repo: ConstituencyRepository):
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
            status=VoterStatus.ACTIVE.value,
        )
        self.session.add(voter)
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
        await self.session.commit()
        return voter

    def get_voter_by_id(self, voter_id: uuid.UUID) -> Optional[Voter]:
        """Retrieve voter by ID."""
        return self.voter_repo.get_by_id(voter_id)

    def get_voter_by_national_id(self, national_id: str) -> Optional[Voter]:
        """Retrieve voter by government-issued national ID."""
        return self.voter_repo.get_by_national_id(national_id)

    def get_all_voters(self, skip: int = 0, limit: int = 100) -> List[Voter]:
        """Get all voters with pagination."""
        return self.voter_repo.get_all(skip=skip, limit=limit)

    def count_all_voters(self) -> int:
        """Get total count of all voters."""
        return self.voter_repo.count_all()

    def get_voters_by_constituency(self, constituency_id: uuid.UUID, skip: int = 0, limit: int = 100) -> List[Voter]:
        """Retrieve all voters in a specified constituency."""
        return self.voter_repo.get_by_constituency(constituency_id, skip=skip, limit=limit)

    def count_voters_by_constituency(self, constituency_id: uuid.UUID) -> int:
        """Get count of voters in a constituency."""
        return self.voter_repo.count_by_constituency(constituency_id)

    def search_voters(
        self, search_term: str, constituency_id: Optional[uuid.UUID] = None, skip: int = 0, limit: int = 100
    ) -> List[Voter]:
        """Search voters by name or national ID with pagination."""
        return self.voter_repo.search_voters(search_term, constituency_id=constituency_id, skip=skip, limit=limit)

    def count_search_voters(self, search_term: str, constituency_id: Optional[uuid.UUID] = None) -> int:
        """Get count of search results."""
        return self.voter_repo.count_search_voters(search_term, constituency_id=constituency_id)

    async def update_voter(
        self,
        voter_id: uuid.UUID,
        updates: Dict[str, Any],
        actor: User,
    ) -> Voter:
        """Update voter details."""
        voter = await self.voter_repo.get_by_id_for_update(voter_id)
        if not voter:
            raise VoterNotFoundError(f"Voter '{voter_id}' not found")
        if set(updates).issubset({"status"}):
            authorize_action(actor, "voter.status", voter.constituency_id)
        else:
            authorize_action(actor, "voter.register", voter.constituency_id)

        if "full_name" in updates:
            if not updates["full_name"]:
                raise ValidationError("Full name cannot be empty")
            voter.full_name = updates["full_name"]

        if "constituency_id" in updates:
            constituency = await self.constituency_repo.get_by_id(updates["constituency_id"])
            if not constituency:
                raise ConstituencyNotFoundError(f"Constituency '{updates['constituency_id']}' not found")
            authorize_action(actor, "voter.register", updates["constituency_id"])
            voter.constituency_id = updates["constituency_id"]

        if "status" in updates:
            if updates["status"] not in [s.value for s in VoterStatus]:
                raise ValidationError(f"Invalid status: {updates['status']}")
            validate_voter_transition(voter.status, updates["status"])
            voter.status = updates["status"]

        await self.session.commit()
        return voter

    async def deactivate_voter(self, voter_id: uuid.UUID, actor: User) -> bool:
        """Deactivate a voter profile."""
        await self.update_voter(voter_id, {"status": VoterStatus.INACTIVE.value}, actor)
        return True

    async def activate_voter(self, voter_id: uuid.UUID, actor: User) -> bool:
        """Activate a voter profile."""
        await self.update_voter(voter_id, {"status": VoterStatus.ACTIVE.value}, actor)
        return True
