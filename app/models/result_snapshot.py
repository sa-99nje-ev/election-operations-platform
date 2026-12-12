from datetime import datetime
import uuid
from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base


class ResultSnapshot(Base):
    __tablename__ = 'result_snapshots'
    __table_args__ = (CheckConstraint('total_votes >= 0',name='ck_snapshot_votes_nonnegative'),
                      CheckConstraint('length(snapshot_sha256)=64',name='ck_snapshot_digest_length'))
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True),primary_key=True,default=uuid.uuid4)
    election_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True),ForeignKey('elections.id',ondelete='RESTRICT'),nullable=False,unique=True)
    snapshot_json: Mapped[str] = mapped_column(Text,nullable=False)
    snapshot_sha256: Mapped[str] = mapped_column(String(64),nullable=False)
    total_votes: Mapped[int] = mapped_column(BigInteger,nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True),ForeignKey('users.id',ondelete='RESTRICT'),nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now(),nullable=False)
    audit_sequence: Mapped[int] = mapped_column(BigInteger,ForeignKey('audit_logs.sequence_number',ondelete='RESTRICT'),nullable=False,unique=True)
