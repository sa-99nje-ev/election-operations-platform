"""One-time synthetic account activation state; never store a plaintext code."""
import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AccountActivation(Base):
    __tablename__ = 'account_activations'
    __table_args__ = (
        CheckConstraint("status IN ('PENDING','CONSUMED','EXPIRED','REVOKED')", name='ck_activation_status'),
        CheckConstraint("length(code_hash)=64", name='ck_activation_code_hash_length'),
        CheckConstraint("expires_at > created_at", name='ck_activation_expiry'),
        CheckConstraint("(status='CONSUMED' AND consumed_user_id IS NOT NULL AND consumed_at IS NOT NULL) OR (status<>'CONSUMED' AND consumed_user_id IS NULL AND consumed_at IS NULL)", name='ck_activation_consumption'),
        Index('uq_activation_pending_voter', 'voter_id', unique=True,
              postgresql_where=text("status='PENDING'"), sqlite_where=text("status='PENDING'")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    voter_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey('voters.id', ondelete='RESTRICT'), nullable=False)
    verification_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey('identity_verifications.id', ondelete='RESTRICT'), nullable=False, unique=True)
    approved_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default='PENDING')
    consumed_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
