from __future__ import annotations
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from sqlalchemy import String, Boolean, DateTime, ForeignKey, CheckConstraint, Integer, Index, false, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates
from app.database import Base

if TYPE_CHECKING:
    from app.models.voter import Voter
    from app.models.candidate import Candidate
    from app.models.audit_log import AuditLog
    from app.models.refresh_token import RefreshToken


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('Admin','Election_Officer','Polling_Officer','Candidate','Voter')", name="ck_user_role"),
                      CheckConstraint("token_version >= 0", name="ck_users_token_version_nonnegative"),
                      CheckConstraint("failed_login_count >= 0", name="ck_users_failed_login_count_nonnegative"))

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    username: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    constituency_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("constituencies.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    failed_login_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())

    voters: Mapped[list["Voter"]] = relationship("Voter", back_populates="user")
    candidates: Mapped[list["Candidate"]] = relationship("Candidate", back_populates="user")
    audit_logs: Mapped[list["AuditLog"]] = relationship(
        "AuditLog",
        foreign_keys="[AuditLog.actor_id]",
        back_populates="actor",
    )
    refresh_tokens: Mapped[list["RefreshToken"]] = relationship("RefreshToken", back_populates="user")

    @validates("role")
    def normalize_role(self, key, value):
        # Preserve compatibility with existing upper/mixed-case ORM callers.
        roles = {"ADMIN": "Admin", "ELECTION_OFFICER": "Election_Officer", "POLLING_OFFICER": "Polling_Officer",
                 "CANDIDATE": "Candidate", "VOTER": "Voter"}
        if not isinstance(value, str) or value.upper() not in roles:
            raise ValueError("Unsupported user role")
        return roles[value.upper()]


Index("uq_users_username_lower", func.lower(User.username), unique=True)
