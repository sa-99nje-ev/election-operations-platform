"""
SQLAlchemy ORM models package.

This package contains all database models for the election operations platform.
Models are built using SQLAlchemy 2.0 declarative style with proper relationships,
constraints, and indexes.

Available Models:
    - User: User accounts with role-based access control
    - Constituency: Electoral districts/constituencies
    - Voter: Registered voters
    - Candidate: Election candidates
    - PollingBooth: Physical voting locations
    - VotingRecord: Individual vote records (with duplicate prevention)
    - AuditLog: Security and compliance audit trail
    - RefreshToken: JWT refresh token storage
"""

from app.models.user import User
from app.models.account_activation import AccountActivation
from app.models.auth_rate_window import AuthRateWindow
from app.models.constituency import Constituency
from app.models.voter import Voter
from app.models.candidate import Candidate
from app.models.polling_booth import PollingBooth
from app.models.voting_record import VotingRecord
from app.models.ballot_selection import BallotSelection
from app.models.identity_verification import IdentityVerification
from app.models.election import Election
from app.models.election_candidate import ElectionCandidate
from app.models.result_snapshot import ResultSnapshot
from app.models.audit_log import AuditLog
from app.models.refresh_token import RefreshToken
from app.models.outbox_event import OutboxEvent
from app.models.audit_chain_state import AuditChainState
from app.models.audit_checkpoint import AuditCheckpoint

__all__ = [
    "User",
    "AccountActivation",
    "AuthRateWindow",
    "Constituency",
    "Voter",
    "Candidate",
    "PollingBooth",
    "VotingRecord",
    "BallotSelection",
    "IdentityVerification",
    "Election",
    "ElectionCandidate",
    "ResultSnapshot",
    "AuditLog",
    "RefreshToken",
    "OutboxEvent",
    "AuditChainState",
    "AuditCheckpoint",
]
