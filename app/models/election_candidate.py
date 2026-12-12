from datetime import datetime
from uuid import UUID
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, String, func
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base


class ElectionCandidate(Base):
    __tablename__ = 'election_candidates'
    __table_args__ = (
        ForeignKeyConstraint(['candidate_id','constituency_id'],['candidates.id','candidates.constituency_id'],name='fk_ec_candidate_constituency',ondelete='RESTRICT'),
        CheckConstraint("(status='REGISTERED' AND withdrawn_at IS NULL) OR (status='WITHDRAWN' AND withdrawn_at IS NOT NULL)",name='ck_election_candidate_state'),
        Index('ix_ec_election_scope_status','election_id','constituency_id','status'),
    )
    election_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),ForeignKey('elections.id',ondelete='RESTRICT'),primary_key=True)
    candidate_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),primary_key=True)
    constituency_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),nullable=False)
    status: Mapped[str] = mapped_column(String(20),default='REGISTERED',server_default='REGISTERED',nullable=False)
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now(),nullable=False)
    registered_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True),ForeignKey('users.id',ondelete='RESTRICT'),nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),nullable=True)
