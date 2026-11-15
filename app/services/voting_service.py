"""
Voting Service - validates business rules and persists accepted ballots atomically.
"""

import hashlib
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from opentelemetry import trace

from app.models.ballot_selection import BallotSelection
from app.models.outbox_event import OutboxEvent
from app.models.voting_record import VotingRecord
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.candidate_repository import CandidateRepository
from app.repositories.election_repository import ElectionRepository
from app.repositories.outbox_event_repository import OutboxEventRepository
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
    ValidationError,
    VoterNotFoundError,
)
from app.core.tracing import inject_trace_context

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
    ) -> Dict[str, Any]:
        """Persist a ballot atomically and ensure idempotent replays return the original result."""
        existing_record = await self.voting_record_repo.get_by_idempotency_key(idempotency_key)
        if existing_record:
            if (
                existing_record.voter_id == voter_id
                and existing_record.candidate_id == candidate_id
                and (existing_record.booth_id or existing_record.polling_booth_id) == booth_id
                and existing_record.election_id == election_id
            ):
                return {
                    "status": "COMMITTED",
                    "request_id": str(existing_record.request_id or existing_record.id),
                    "transaction_id": str(existing_record.id),
                    "idempotency_key": existing_record.idempotency_key,
                    "election_id": str(existing_record.election_id),
                    "replayed": True,
                }
            raise DuplicateVoteError(
                f"Idempotency key '{idempotency_key}' was already used with a different ballot payload"
            )

        election = await self.election_repo.get_by_id_for_voting(election_id)
        if not election:
            raise ValidationError(f"Election '{election_id}' not found")

        # Recheck after acquiring the election's shared lock to observe any retry
        # that committed between the initial lookup and this transaction.
        existing_record = await self.voting_record_repo.get_by_idempotency_key(idempotency_key)
        if existing_record:
            if (
                existing_record.voter_id == voter_id
                and existing_record.candidate_id == candidate_id
                and (existing_record.booth_id or existing_record.polling_booth_id) == booth_id
                and existing_record.election_id == election_id
            ):
                return {
                    "status": "COMMITTED",
                    "request_id": str(existing_record.request_id or existing_record.id),
                    "transaction_id": str(existing_record.id),
                    "idempotency_key": existing_record.idempotency_key,
                    "election_id": str(existing_record.election_id),
                    "replayed": True,
                }
            raise DuplicateVoteError(
                f"Idempotency key '{idempotency_key}' was already used with a different ballot payload"
            )

        if election.status != ElectionStatus.OPEN.value:
            raise ElectionNotActiveError(f"Election '{election.name}' is not open for voting")

        voter = await self.voter_repo.get_by_id(voter_id)
        if not voter or voter.status != VoterStatus.ACTIVE.value:
            raise VoterNotFoundError(f"Voter '{voter_id}' is not active or registered")

        candidate = await self.candidate_repo.get_by_id(candidate_id)
        if not candidate:
            raise CandidateNotFoundError(f"Candidate '{candidate_id}' not found")
        if voter.constituency_id != candidate.constituency_id:
            raise CandidateNotInConstituencyError("Candidate is not in voter's constituency")

        booth = await self.booth_repo.get_by_id_for_update(booth_id)

        if not booth:
            raise BoothNotFoundError(f"Booth '{booth_id}' not found")

        if booth.status != BoothStatus.OPEN.value:
            raise BoothClosedError(f"Polling booth '{booth_id}' is closed")

        if booth.constituency_id != voter.constituency_id:
            raise InvalidConstituencyError("Booth is not in voter's constituency")

        # The exclusive booth lock serializes requests for this booth.
        # Recheck after acquiring it to observe committed concurrent votes.
        existing_record = await self.voting_record_repo.get_by_idempotency_key(idempotency_key)

        if existing_record:
            same_payload = (
                existing_record.voter_id == voter_id
                and existing_record.candidate_id == candidate_id
                and (existing_record.booth_id or existing_record.polling_booth_id) == booth_id
                and existing_record.election_id == election_id
            )

            if same_payload:
                return {
                    "status": "COMMITTED",
                    "request_id": str(existing_record.request_id or existing_record.id),
                    "transaction_id": str(existing_record.id),
                    "idempotency_key": existing_record.idempotency_key,
                    "election_id": str(existing_record.election_id),
                    "replayed": True,
                }

            raise DuplicateVoteError(
                f"Idempotency key '{idempotency_key}' was already used with a different ballot payload"
            )

        if await self.voting_record_repo.get_by_voter_and_election(voter_id, election_id):
            raise DuplicateVoteError(f"Voter '{voter_id}' has already voted in election '{election_id}'")

        request_id = uuid.uuid4()

        record = VotingRecord(
            request_id=request_id,
            election_id=election_id,
            voter_id=voter_id,
            candidate_id=candidate_id,
            booth_id=booth_id,
            polling_booth_id=booth_id,
            idempotency_key=idempotency_key,
            status="COMMITTED",
            transaction_id=str(uuid.uuid4()),
            timestamp=datetime.now(timezone.utc),
        )

        selection_hash = hashlib.sha256(
            f"{election_id}:{voter_id}:{candidate_id}:{booth_id}:{idempotency_key}".encode("utf-8")
        ).hexdigest()
        ballot_selection = BallotSelection(
            voting_record_id=record.id,
            candidate_id=candidate_id,
            booth_id=booth_id,
            selection_hash=selection_hash,
        )

        try:
            with trace.get_tracer(__name__).start_as_current_span("vote.acceptance.commit"):
                self.session.add(record)
                await self.session.flush()
                ballot_selection.voting_record_id = record.id
                self.session.add(ballot_selection)

                outbox_event = OutboxEvent(
                    aggregate_type="voting_record",
                    aggregate_id=record.id,
                    event_type="vote.accepted",
                    payload=json.dumps(
                        {
                            "vote_id": str(record.id),
                        },
                        sort_keys=True,
                    ),
                    trace_context=json.dumps(inject_trace_context(), sort_keys=True),
                )
                self.session.add(outbox_event)
                await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            existing_record = await self.voting_record_repo.get_by_idempotency_key(idempotency_key)
            if existing_record:
                if (
                    existing_record.voter_id == voter_id
                    and existing_record.candidate_id == candidate_id
                    and (existing_record.booth_id or existing_record.polling_booth_id) == booth_id
                    and existing_record.election_id == election_id
                ):
                    return {
                        "status": "COMMITTED",
                        "request_id": str(existing_record.request_id or existing_record.id),
                        "transaction_id": str(existing_record.id),
                        "idempotency_key": existing_record.idempotency_key,
                        "election_id": str(existing_record.election_id),
                        "replayed": True,
                    }
                raise DuplicateVoteError(
                    f"Idempotency key '{idempotency_key}' was already used with a different ballot payload"
                )
            raise DuplicateVoteError(f"Voter '{voter_id}' has already voted in election '{election_id}'")
        except Exception:
            await self.session.rollback()
            raise

        logger.info(
            "Vote accepted in database transaction",
            extra={
                "request_id": str(request_id),
                "trace_id": trace_id,
                "status": "COMMITTED",
            },
        )

        return {
            "status": "COMMITTED",
            "request_id": str(request_id),
            "transaction_id": str(record.id),
            "idempotency_key": idempotency_key,
            "election_id": str(election_id),
            "replayed": False,
        }

    async def validate_and_enqueue_vote(
        self,
        voter_id: uuid.UUID,
        candidate_id: uuid.UUID,
        booth_id: uuid.UUID,
        ip_address: Optional[str] = None,
        trace_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Legacy queue-based validation path retained for compatibility. Do not use for authoritative storage."""
        voter = await self.voter_repo.get_by_id(voter_id)
        if not voter or voter.status != VoterStatus.ACTIVE.value:
            raise VoterNotFoundError(f"Voter '{voter_id}' is not active or registered")

        if await self.voting_record_repo.voter_has_voted(voter_id):
            raise DuplicateVoteError(f"Voter '{voter_id}' has already voted")

        candidate = await self.candidate_repo.get_by_id(candidate_id)
        if not candidate:
            raise CandidateNotFoundError(f"Candidate '{candidate_id}' not found")
        if voter.constituency_id != candidate.constituency_id:
            raise CandidateNotInConstituencyError("Candidate is not in voter's constituency")

        booth = await self.booth_repo.get_by_id(booth_id)
        if not booth:
            raise BoothNotFoundError(f"Booth '{booth_id}' not found")
        if booth.status != BoothStatus.OPEN.value:
            raise BoothClosedError(f"Polling booth '{booth_id}' is closed")
        if booth.constituency_id != voter.constituency_id:
            raise InvalidConstituencyError("Booth is not in voter's constituency")

        request_id = str(uuid.uuid4())
        trace_id = trace_id or str(uuid.uuid4())
        payload = {
            "schema_version": 1,
            "api_version": "1.0.0",
            "request_id": request_id,
            "trace_id": trace_id,
            "voter_id": str(voter_id),
            "candidate_id": str(candidate_id),
            "booth_id": str(booth_id),
            "ip_address": ip_address,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "constituency_id": str(voter.constituency_id),
        }

        logger.info(
            "Vote validated and queued into ARQ",
            extra={
                "request_id": request_id,
                "trace_id": trace_id,
                "voter_id": str(voter_id),
                "candidate_id": str(candidate_id),
                "booth_id": str(booth_id),
                "status": "ENQUEUED",
            },
        )

        return payload

    async def has_voted(self, voter_id: uuid.UUID) -> bool:
        """Check if voter has already voted (async read-only)."""
        return await self.voting_record_repo.voter_has_voted(voter_id)
