"""
Candidate management service for registration, filtering, and candidate limit checks.
"""

import uuid
from typing import Optional, List, Dict, Any
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import SQLAlchemyError

from app.models.candidate import Candidate
from app.models.user import User
from app.services.audit_events import append_event
from app.repositories.candidate_repository import CandidateRepository
from app.repositories.constituency_repository import ConstituencyRepository
from app.utils.enums import CONFIG
from app.utils.authorization import authorize_action
from app.utils.exceptions import (
    DuplicateCandidateError,
    ConstituencyNotFoundError,
    MaxCandidatesReachedError,
    CandidateNotFoundError,
    DatabaseError,
    ValidationError,
)


class CandidateService:
    """Business service for candidate operations."""

    def __init__(
        self, session: AsyncSession, candidate_repo: CandidateRepository, constituency_repo: ConstituencyRepository
    ):
        self.session = session
        self.candidate_repo = candidate_repo
        self.constituency_repo = constituency_repo

    async def register_candidate(
        self,
        payload,
        actor: User,
    ) -> Candidate:
        """Register a new candidate after enforcing national ID uniqueness and candidate limits."""
        constituency_id = payload.constituency_id
        authorize_action(actor, "candidate.register", constituency_id)
        existing = await self.session.scalar(select(Candidate.id).where(Candidate.national_id == payload.national_id))
        if existing:
            raise DuplicateCandidateError(
                f"National ID '{payload.national_id}' already registered to a candidate",
                {"national_id": payload.national_id},
            )

        constituency = await self.constituency_repo.get_for_update(constituency_id)
        if not constituency:
            raise ConstituencyNotFoundError(
                f"Constituency '{constituency_id}' not found", {"constituency_id": str(constituency_id)}
            )

        candidate_count = await self.session.scalar(
            select(func.count()).select_from(Candidate).where(Candidate.constituency_id == constituency_id)
        )
        if candidate_count >= CONFIG.MAX_CANDIDATES_PER_CONSTITUENCY:
            raise MaxCandidatesReachedError(
                f"Constituency '{constituency_id}' has reached the candidate limit "
                f"({CONFIG.MAX_CANDIDATES_PER_CONSTITUENCY})",
                {"constituency_id": str(constituency_id), "limit": CONFIG.MAX_CANDIDATES_PER_CONSTITUENCY},
            )

        candidate = Candidate(
            national_id=payload.national_id,
            full_name=payload.full_name,
            party=payload.party,
            constituency_id=constituency_id,
        )
        self.session.add(candidate)
        await self.session.flush()
        await append_event(self.session,"CANDIDATE_REGISTERED",actor.id,candidate.id)
        await self.session.commit()
        return candidate
