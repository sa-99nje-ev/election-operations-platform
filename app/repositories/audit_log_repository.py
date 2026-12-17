"""
Audit log repository for database operations on AuditLog entities.

This module implements the AuditLogRepository class that provides specialized
database operations for AuditLog entities for comprehensive logging and auditing.
"""

import hashlib
import json
from typing import Optional, List, Dict, Any
from sqlalchemy.orm import Session
from sqlalchemy import and_, or_, func, select, text, true
import uuid
from datetime import datetime, date, timedelta, timezone

from app.models.audit_log import AuditLog
from app.models.audit_chain_state import AuditChainState
from .base import BaseRepository


class AuditLogRepository(BaseRepository[AuditLog]):
    """
    Repository for AuditLog entity operations.

    Provides specialized queries and operations for AuditLog entities beyond
    the generic CRUD operations from BaseRepository.
    """

    def __init__(self, session: Session):
        """
        Initialize AuditLogRepository with AuditLog model class.

        Args:
            session: SQLAlchemy database session
        """
        super().__init__(AuditLog, session)


    @staticmethod
    def _compute_entry_hash(
        entry_id: uuid.UUID,
        sequence_number: int,
        event_type: str,
        actor_id: Optional[uuid.UUID],
        target_id: Optional[uuid.UUID],
        outcome: str,
        ip_address: Optional[str],
        previous_hash: Optional[str],
        created_at: datetime,
        hash_version: int = 1,
        details: str | None = None,
    ) -> str:
        payload = {
            "id": str(entry_id),
            "sequence_number": sequence_number,
            "event_type": event_type,
            "actor_id": str(actor_id) if actor_id else None,
            "target_id": str(target_id) if target_id else None,
            "outcome": outcome,
            "ip_address": ip_address,
            "previous_hash": previous_hash,
            "created_at": (
                created_at.replace(tzinfo=timezone.utc)
                if created_at.tzinfo is None
                else created_at.astimezone(timezone.utc)
            ).isoformat(timespec="microseconds"),
        }
        if hash_version == 2 and details is not None:
            payload.update(hash_version=2, details=details)
        elif hash_version != 1 or details is not None:
            raise ValueError("Unsupported audit hash version")
        digest = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(digest.encode("utf-8")).hexdigest()

    def create_audit_log(
        self,
        event_type: str,
        actor_id: Optional[uuid.UUID],
        target_id: Optional[uuid.UUID],
        outcome: str,
        ip_address: Optional[str] = None,
        details: dict | None = None,
    ) -> AuditLog:
        """
        Create a new audit log entry.

        Args:
            event_type: Type of event being logged
            actor_id: ID of the user performing the action
            target_id: ID of the resource being acted upon
            outcome: Outcome of the action (success, failure)
            ip_address: Optional IP address of the client

        Returns:
            Created AuditLog entity
        """
        valid_outcomes = ["success", "failure"]
        if outcome not in valid_outcomes:
            raise ValueError(f"Invalid outcome: {outcome}. Must be one of: {valid_outcomes}")

        # PostgreSQL computes every new public-schema runtime entry. The legacy
        # implementation below is retained for SQLite and historical owner-only schema tests.
        if self.session.get_bind().dialect.name == 'postgresql':
            schema, installed = self.session.execute(text("SELECT current_schema(), to_regprocedure(format('%I.eop_audit_append(text,uuid,uuid,text,text)', current_schema())) IS NOT NULL")).one()
            if installed:
                qualified = self.session.get_bind().dialect.identifier_preparer.quote_schema(schema)
                if ip_address is not None:
                    raise ValueError('New runtime audit IP storage is not permitted')
                metadata = json.dumps(details if details is not None else {},sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False)
                self.session.flush()
                ident = self.session.scalar(text(f"SELECT {qualified}.eop_audit_append(CAST(:event AS text),CAST(:actor AS uuid),CAST(:target AS uuid),CAST(:outcome AS text),CAST(:details AS text))"), {'event':event_type,'actor':actor_id,'target':target_id,'outcome':outcome,'details':metadata})
                return self.session.get(AuditLog,ident)
            if schema == 'public' and self.session.scalar(text("SELECT pg_has_role(current_user,'election_api_role','MEMBER')")):
                raise RuntimeError('M09 append function required for runtime')

        state = (
            self.session.execute(select(AuditChainState).where(AuditChainState.id == 1).with_for_update())
            .scalars()
            .first()
        )
        if state is None:
            state = AuditChainState(id=1, latest_hash=None, next_sequence=1)
            self.session.add(state)
            self.session.flush()

        entry_id = uuid.uuid4()
        sequence_number = state.next_sequence
        previous_hash = state.latest_hash
        created_at = datetime.now(timezone.utc)
        version = 2 if details is not None else 1
        details_json = json.dumps(details, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False) if details is not None else None
        entry_hash = self._compute_entry_hash(
            entry_id=entry_id,
            sequence_number=sequence_number,
            event_type=event_type,
            actor_id=actor_id,
            target_id=target_id,
            outcome=outcome,
            ip_address=ip_address,
            previous_hash=previous_hash,
            created_at=created_at,
            hash_version=version, details=details_json,
        )

        audit_log = AuditLog(
            id=entry_id,
            event_type=event_type,
            actor_id=actor_id,
            target_id=target_id,
            outcome=outcome,
            ip_address=ip_address,
            sequence_number=sequence_number,
            previous_hash=previous_hash,
            entry_hash=entry_hash,
            created_at=created_at,
            hash_version=version, details=details_json,
        )

        self.session.add(audit_log)
        state.latest_hash = entry_hash
        state.next_sequence += 1
        self.session.flush()

        return audit_log

    def verify_chain(self) -> Dict[str, Any]:
        rows = self.session.execute(select(AuditChainState,AuditLog).select_from(AuditChainState).outerjoin(AuditLog,true()).where(AuditChainState.id==1).order_by(AuditLog.sequence_number).execution_options(populate_existing=True)).all()
        state = rows[0][0] if rows else None
        entries = [r[1] for r in rows if r[1] is not None]
        previous_hash = None

        for expected_sequence, entry in enumerate(entries, start=1):
            if entry.sequence_number != expected_sequence:
                return {
                    "valid": False,
                    "entries_checked": expected_sequence - 1,
                    "error": "sequence_gap",
                }
            if entry.previous_hash != previous_hash:
                return {
                    "valid": False,
                    "entries_checked": expected_sequence - 1,
                    "error": "previous_hash_mismatch",
                }

            expected_hash = self._compute_entry_hash(
                entry_id=entry.id,
                sequence_number=entry.sequence_number,
                event_type=entry.event_type,
                actor_id=entry.actor_id,
                target_id=entry.target_id,
                outcome=entry.outcome,
                ip_address=entry.ip_address,
                previous_hash=entry.previous_hash,
                created_at=entry.created_at,
                hash_version=entry.hash_version or 1, details=entry.details,
            )
            if entry.entry_hash != expected_hash:
                return {
                    "valid": False,
                    "entries_checked": expected_sequence - 1,
                    "error": "entry_hash_mismatch",
                }
            previous_hash = entry.entry_hash

        if state is None or state.latest_hash != previous_hash or state.next_sequence != len(entries) + 1:
            return {
                "valid": False,
                "entries_checked": len(entries),
                "error": "checkpoint_mismatch",
            }
        return {"valid": True, "entries_checked": len(entries), "error": None}

    async def verify_chain_async(self) -> Dict[str, Any]:
        result = await self.session.execute(select(AuditChainState,AuditLog).select_from(AuditChainState).outerjoin(AuditLog,true()).where(AuditChainState.id==1).order_by(AuditLog.sequence_number).execution_options(populate_existing=True))
        rows = result.all()
        state = rows[0][0] if rows else None
        entries = [r[1] for r in rows if r[1] is not None]
        previous_hash = None

        for expected_sequence, entry in enumerate(entries, start=1):
            if entry.sequence_number != expected_sequence:
                return {
                    "valid": False,
                    "entries_checked": expected_sequence - 1,
                    "error": "sequence_gap",
                }
            if entry.previous_hash != previous_hash:
                return {
                    "valid": False,
                    "entries_checked": expected_sequence - 1,
                    "error": "previous_hash_mismatch",
                }
            expected_hash = self._compute_entry_hash(
                entry_id=entry.id,
                sequence_number=entry.sequence_number,
                event_type=entry.event_type,
                actor_id=entry.actor_id,
                target_id=entry.target_id,
                outcome=entry.outcome,
                ip_address=entry.ip_address,
                previous_hash=entry.previous_hash,
                created_at=entry.created_at,
                hash_version=entry.hash_version or 1, details=entry.details,
            )
            if entry.entry_hash != expected_hash:
                return {
                    "valid": False,
                    "entries_checked": expected_sequence - 1,
                    "error": "entry_hash_mismatch",
                }
            previous_hash = entry.entry_hash

        if state is None or state.latest_hash != previous_hash or state.next_sequence != len(entries) + 1:
            return {
                "valid": False,
                "entries_checked": len(entries),
                "error": "checkpoint_mismatch",
            }
        return {"valid": True, "entries_checked": len(entries), "error": None}


    def log_vote_submission(
        self, voter_id: uuid.UUID, candidate_id: uuid.UUID, outcome: str, ip_address: Optional[str] = None
    ) -> AuditLog:
        """
        Log a vote submission.

        Args:
            voter_id: Voter ID submitting the vote
            candidate_id: Candidate ID being voted for
            outcome: Outcome of the vote submission (success, failure)
            ip_address: Optional IP address of the client

        Returns:
            Created AuditLog entity
        """
        return self.create_audit_log(
            event_type="VOTE_SUBMISSION", actor_id=None, target_id=None, outcome=outcome, ip_address=ip_address
        )
