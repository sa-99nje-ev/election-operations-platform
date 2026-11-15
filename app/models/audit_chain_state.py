from sqlalchemy import BigInteger, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AuditChainState(Base):
    __tablename__ = "audit_chain_state"

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    latest_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    next_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
