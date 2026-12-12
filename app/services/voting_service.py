"""
Voting Service - validates business rules and persists accepted ballots atomically.
"""
from app.models.election_candidate import ElectionCandidate
from sqlalchemy import select

import hashlib
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from opentelemetry import trace

from app.models.ballot_selection import BallotSelection
from app.models.outbox_event import OutboxEvent
from app.models.voting_record import VotingRecord
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.candidate_repository import CandidateRepository
from app.repositories.election_repository import ElectionRepository
from app.repositories.outbox_event_repository import OutboxEventRepository, database_now
from app.repositories.polling_booth_repository import PollingBoothRepository
from app.repositories.voter_repository import VoterRepository
from app.repositories.voting_record_repository import VotingRecordRepository
from app.utils.enums import BoothStatus, ElectionStatus, VoterStatus
from app.utils.exceptions import (
    BoothClosedError,
    BoothNotFoundError,
    CandidateNotFoundError,
    CandidateNotInConstituencyError,
    DuplicateVoteError,
    ElectionNotActiveError,
    InvalidConstituencyError,
    ElectionNotFoundError,
    VoterNotEligibleError,
)
from app.core.tracing import inject_trace_context
from app.core.integrity import vote_constraint

logger = logging.getLogger(__name__)


class VotingService:
    """Business service handling vote eligibility checks and durable vote acceptance."""

    def __init__(
        self,
        session: AsyncSession,
        voting_record_repo: VotingRecordRepository,
        voter_repo: VoterRepository,
        candidate_repo: CandidateRepository,
        booth_repo: PollingBoothRepository,
        audit_log_repo: AuditLogRepository,
        election_repo: ElectionRepository,
        outbox_repo: OutboxEventRepository,
    ):
        self.session = session
        self.voting_record_repo = voting_record_repo
        self.voter_repo = voter_repo
        self.candidate_repo = candidate_repo
        self.booth_repo = booth_repo
        self.audit_log_repo = audit_log_repo
        self.election_repo = election_repo
        self.outbox_repo = outbox_repo

    async def submit_vote(
        self,
        voter_id: uuid.UUID,
        candidate_id: uuid.UUID,
        booth_id: uuid.UUID,
        election_id: uuid.UUID,
        idempotency_key: str,
        ip_address: Optional[str] = None,
        trace_id: Optional[str] = None,
        actor_user_id: uuid.UUID | None = None,
    ) -> Dict[str, Any]:
        """Accept one synthetic ballot atomically; lock election, voter, then booth."""
        def replay(record):
            if (record.voter_id != voter_id or record.candidate_id != candidate_id
                    or record.booth_id != booth_id
                    or record.election_id != election_id):
                raise DuplicateVoteError("Retry conflicts with an existing ballot")
            return {
                "status": "COMMITTED", "request_id": str(record.request_id or record.id),
                "transaction_id": str(record.id), "idempotency_key": record.idempotency_key,
                "election_id": str(record.election_id), "replayed": True,
            }

        try:
            if self.session.get_bind().dialect.name == "postgresql":
                await self.session.execute(text("SET LOCAL lock_timeout = '2s'"))
            election = await self.election_repo.get_by_id_for_voting(election_id)
            if election is None:
                raise ElectionNotFoundError("Election not found")
            voter = await self.voter_repo.get_by_id_for_ballot(voter_id)
            if voter is None or (actor_user_id is not None and voter.user_id != actor_user_id):
                raise VoterNotEligibleError("Voter not eligible")
            # Retry of an already accepted ballot remains valid after closure/suspension,
            # but only after checking current ownership under the voter lock.
            existing = await self.voting_record_repo.get_by_idempotency_key(voter_id, idempotency_key)
            if existing:
                result = replay(existing)
                await self.session.commit()
                return result
            if election.status != ElectionStatus.OPEN.value:
                raise ElectionNotActiveError("Election is not open")
            if voter.status != VoterStatus.ACTIVE.value:
                raise VoterNotEligibleError("Voter not eligible")
            candidate = await self.candidate_repo.get_by_id(candidate_id)
            if not candidate:
                raise CandidateNotFoundError("Candidate not found")
            if voter.constituency_id != candidate.constituency_id:
                raise CandidateNotInConstituencyError("Candidate is not in voter's constituency")
            eligible = await self.session.scalar(select(ElectionCandidate.candidate_id).where(ElectionCandidate.election_id==election_id,ElectionCandidate.candidate_id==candidate_id,ElectionCandidate.constituency_id==voter.constituency_id,ElectionCandidate.status=="REGISTERED"))
            if eligible is None:
                raise CandidateNotInConstituencyError("Candidate is not registered for this election")
            booth = await self.booth_repo.get_by_id_for_update(booth_id)
            if not booth:
                raise BoothNotFoundError("Polling booth not found")
            existing = await self.voting_record_repo.get_by_idempotency_key(voter_id, idempotency_key)
            if existing:
                result = replay(existing)
                await self.session.commit()
                return result
            if booth.status != BoothStatus.OPEN.value:
                raise BoothClosedError("Polling booth is closed")
            if booth.constituency_id != voter.constituency_id:
                raise InvalidConstituencyError("Booth is not in voter's constituency")
            if await self.voting_record_repo.get_by_voter_and_election(voter_id, election_id):
                raise DuplicateVoteError("Voter has already voted in this election")
            request_id = uuid.uuid4()
            record = VotingRecord(
                request_id=request_id, election_id=election_id, voter_id=voter_id,
                candidate_id=candidate_id, booth_id=booth_id, polling_booth_id=booth_id,
                idempotency_key=idempotency_key, status="COMMITTED", transaction_id=str(uuid.uuid4()),
                timestamp=datetime.now(timezone.utc),
            )
            selection_hash = hashlib.sha256(
                f"{election_id}:{voter_id}:{candidate_id}:{booth_id}:{idempotency_key}".encode("utf-8")
            ).hexdigest()
            with trace.get_tracer(__name__).start_as_current_span("vote.acceptance.commit"):
                self.session.add(record)
                await self.session.flush()
                record_id = record.id
                self.session.add(BallotSelection(voting_record_id=record_id, candidate_id=candidate_id,
                                                 booth_id=booth_id, selection_hash=selection_hash))
                self.session.add(OutboxEvent(aggregate_type="voting_record", aggregate_id=record_id,
                                             event_type="vote.accepted", payload=json.dumps({"vote_id": str(record_id)}, sort_keys=True),
                                             trace_context=json.dumps(inject_trace_context(), sort_keys=True),
                                             available_at=await database_now(self.session)))
                await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            if vote_constraint(exc) not in {"uq_voting_records_voter_idempotency", "uq_voting_records_voter_election"}:
                raise
            # Reacquire voter lock and validate ownership before resolving an insert race.
            try:
                if self.session.get_bind().dialect.name == "postgresql":
                    await self.session.execute(text("SET LOCAL lock_timeout = '2s'"))
                voter = await self.voter_repo.get_by_id_for_ballot(voter_id)
                if voter is None or (actor_user_id is not None and voter.user_id != actor_user_id):
                    raise VoterNotEligibleError("Voter not eligible")
                existing = await self.voting_record_repo.get_by_idempotency_key(voter_id, idempotency_key)
                if existing:
                    result = replay(existing)
                    await self.session.commit()
                    return result
                if await self.voting_record_repo.get_by_voter_and_election(voter_id, election_id):
                    raise DuplicateVoteError("Voter has already voted in this election")
            finally:
                await self.session.rollback()
            raise
        except Exception:
            await self.session.rollback()
            raise

        logger.info("Vote accepted in database transaction", extra={"request_id": str(request_id), "trace_id": trace_id, "status": "COMMITTED"})
        return {"status": "COMMITTED", "request_id": str(request_id), "transaction_id": str(record_id),
                "idempotency_key": idempotency_key, "election_id": str(election_id), "replayed": False}

    async def has_voted(self, voter_id: uuid.UUID) -> bool:
        """Check if voter has already voted (async read-only)."""
        return await self.voting_record_repo.voter_has_voted(voter_id)
