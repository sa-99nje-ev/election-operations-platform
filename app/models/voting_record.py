from __future__ import annotations
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy import String, ForeignKey, DateTime, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.voter import Voter
    from app.models.candidate import Candidate
    from app.models.polling_booth import PollingBooth
    from app.models.ballot_selection import BallotSelection
    from app.models.election import Election


class VotingRecord(Base):
    __tablename__ = "voting_records"
    __table_args__ = (
        sa.ForeignKeyConstraint(["election_id","candidate_id"],["election_candidates.election_id","election_candidates.candidate_id"],name="fk_vote_election_candidate",ondelete="RESTRICT"),
        sa.Index("ix_vote_election_candidate","election_id","candidate_id"),
        sa.UniqueConstraint("voter_id", "election_id", name="uq_voting_records_voter_election"),
        sa.UniqueConstraint("voter_id", "idempotency_key", name="uq_voting_records_voter_idempotency"),
        sa.CheckConstraint("polling_booth_id IS NOT NULL AND polling_booth_id = booth_id", name="ck_vote_booth_agreement"),
        sa.CheckConstraint("status IS NOT NULL AND status = 'COMMITTED'", name="ck_vote_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    request_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        unique=True,
        nullable=True,
    )
    election_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("elections.id", ondelete="RESTRICT"),
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(128),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(String(20), default="COMMITTED", nullable=False)
    voter_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("voters.id", ondelete="RESTRICT"),
        nullable=False,
    )
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("candidates.id", ondelete="RESTRICT"),
        nullable=False,
    )
    booth_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("polling_booths.id", ondelete="RESTRICT"),
        nullable=False,
    )
    polling_booth_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("polling_booths.id"),
        nullable=True,
    )
    transaction_id: Mapped[str] = mapped_column(String(64), nullable=True)
    voted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    voter: Mapped["Voter"] = relationship("Voter", back_populates="voting_records")
    candidate: Mapped["Candidate"] = relationship("Candidate", back_populates="voting_records")
    election: Mapped["Election"] = relationship("Election", back_populates="voting_records")
    booth: Mapped["PollingBooth"] = relationship(
        "PollingBooth",
        back_populates="voting_records",
        foreign_keys=[booth_id],
    )
    ballot_selection: Mapped["BallotSelection"] = relationship(
        "BallotSelection",
        back_populates="voting_record",
        uselist=False,
        cascade="all, delete-orphan",
    )
