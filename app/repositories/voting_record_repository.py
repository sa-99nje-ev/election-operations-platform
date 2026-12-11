from typing import Optional, Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.voting_record import VotingRecord
from app.repositories.base import BaseRepository


class VotingRecordRepository(BaseRepository[VotingRecord]):
    def __init__(self, session: AsyncSession):
        super().__init__(VotingRecord, session)

    async def voter_has_voted(self, voter_id: UUID, election_id: Optional[UUID] = None) -> bool:
        """Check whether a voter has already cast a ballot for an election."""
        stmt = select(VotingRecord).where(VotingRecord.voter_id == voter_id)
        if election_id is not None:
            stmt = stmt.where(VotingRecord.election_id == election_id)
        result = await self.session.execute(stmt)
        return result.scalars().first() is not None

    async def get_by_idempotency_key(self, voter_id: UUID, idempotency_key: str) -> Optional[VotingRecord]:
        """Return the original vote record for a given idempotency key."""
        stmt = select(VotingRecord).where(
            VotingRecord.voter_id == voter_id, VotingRecord.idempotency_key == idempotency_key
        )
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def get_by_voter_and_election(self, voter_id: UUID, election_id: UUID) -> Optional[VotingRecord]:
        stmt = select(VotingRecord).where(
            VotingRecord.voter_id == voter_id,
            VotingRecord.election_id == election_id,
        )
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def get_by_request_id(self, request_id: str) -> Optional[VotingRecord]:
        """Find voting record by idempotent request UUID."""
        stmt = select(VotingRecord).where(VotingRecord.request_id == request_id)
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def count_votes_for_candidate(self, candidate_id: UUID) -> int:
        """Calculate total votes accumulated by candidate."""
        stmt = select(VotingRecord).where(VotingRecord.candidate_id == candidate_id)
        result = await self.session.execute(stmt)
        return len(result.scalars().all())

    async def get_candidate_results_by_constituency(self, constituency_id: UUID) -> Sequence[tuple[UUID, int]]:
        """Aggregate vote tallies per candidate within a constituency."""
        from app.models.candidate import Candidate

        stmt = (
            select(VotingRecord.candidate_id, func.count(VotingRecord.id))
            .join(Candidate, VotingRecord.candidate_id == Candidate.id)
            .where(Candidate.constituency_id == constituency_id)
            .group_by(VotingRecord.candidate_id)
        )
        result = await self.session.execute(stmt)
        return result.all()
