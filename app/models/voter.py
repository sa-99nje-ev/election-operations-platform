from __future__ import annotations
from datetime import datetime
from sqlalchemy import DateTime, Index, func
import uuid
from datetime import date
from typing import TYPE_CHECKING
from sqlalchemy import String, Date, ForeignKey, UniqueConstraint, CheckConstraint, SmallInteger
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.database import Base

if TYPE_CHECKING:
    from app.models.constituency import Constituency
    from app.models.user import User
    from app.models.voting_record import VotingRecord


class Voter(Base):
    __tablename__ = "voters"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now(),nullable=False)
    __table_args__ = (
        Index("ix_voters_scope_cursor","constituency_id","created_at","id"),
        Index("ix_voters_cursor","created_at","id"),
        UniqueConstraint("user_id", name="uq_voters_user_id"),
        CheckConstraint("status IN ('active','inactive','suspended','pending_activation')", name="ck_voter_status"),
        CheckConstraint("ballot_lock_marker = 0", name="ck_voters_ballot_lock_marker_zero"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    national_id: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(100), nullable=False)
    dob: Mapped[date] = mapped_column(Date, nullable=False)
    constituency_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("constituencies.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)
    ballot_lock_marker: Mapped[int] = mapped_column(SmallInteger(), default=0, server_default="0", nullable=False)

    constituency: Mapped["Constituency"] = relationship("Constituency", back_populates="voters")
    user: Mapped["User"] = relationship("User", foreign_keys=[user_id])
    voting_records: Mapped[list["VotingRecord"]] = relationship("VotingRecord", back_populates="voter")
