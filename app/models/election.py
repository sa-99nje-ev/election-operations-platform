from __future__ import annotations
from sqlalchemy import ForeignKey, Index

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, SmallInteger, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.voting_record import VotingRecord


class Election(Base):
    __tablename__ = "elections"
    __table_args__ = (
        Index("ix_elections_cursor","created_at","id"),
        CheckConstraint("(status='CERTIFIED' AND certified_at IS NOT NULL AND certified_by IS NOT NULL) OR (status<>'CERTIFIED' AND certified_at IS NULL AND certified_by IS NULL)",name="ck_elections_certification_state"),
        CheckConstraint("ballot_lock_marker = 0", name="ck_elections_ballot_lock_marker"),
        CheckConstraint("status IN ('DRAFT','SCHEDULED','OPEN','CLOSED','CERTIFIED')", name="ck_election_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="DRAFT", nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    ballot_lock_marker: Mapped[int] = mapped_column(SmallInteger(), default=0, server_default="0", nullable=False)

    certified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),nullable=True)
    certified_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True),ForeignKey("users.id",name="fk_elections_certified_by",ondelete="RESTRICT"),nullable=True)

    voting_records: Mapped[list["VotingRecord"]] = relationship("VotingRecord", back_populates="election")
