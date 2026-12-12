from __future__ import annotations
from datetime import datetime
from sqlalchemy import DateTime, Index, func
import uuid
from typing import TYPE_CHECKING
from sqlalchemy import String, Integer, ForeignKey, CheckConstraint, SmallInteger
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.database import Base

if TYPE_CHECKING:
    from app.models.constituency import Constituency
    from app.models.voting_record import VotingRecord


class PollingBooth(Base):
    __tablename__ = "polling_booths"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now(),nullable=False)
    __table_args__ = (
        Index("ix_polling_booths_scope_cursor","constituency_id","created_at","id"),
        Index("ix_polling_booths_cursor","created_at","id"),
        CheckConstraint("ballot_lock_marker = 0", name="ck_polling_booths_ballot_lock_marker"),
        CheckConstraint("status IN ('OPEN','CLOSED')", name="ck_booth_status"),
        CheckConstraint("capacity BETWEEN 1 AND 10000", name="ck_booth_capacity"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    booth_code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    location: Mapped[str] = mapped_column(String(255), nullable=False)
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    constituency_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("constituencies.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(20), default="CLOSED", nullable=False)
    ballot_lock_marker: Mapped[int] = mapped_column(SmallInteger(), default=0, server_default="0", nullable=False)

    constituency: Mapped["Constituency"] = relationship("Constituency", back_populates="polling_booths")
    voting_records: Mapped[list["VotingRecord"]] = relationship(
        "VotingRecord", back_populates="booth", foreign_keys="VotingRecord.booth_id"
    )
