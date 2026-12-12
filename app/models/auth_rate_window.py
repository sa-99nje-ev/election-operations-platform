"""No identities or secrets are stored in rate-limit rows."""
from sqlalchemy import BigInteger, CheckConstraint, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base

class AuthRateWindow(Base):
    __tablename__='auth_rate_windows'
    __table_args__=(CheckConstraint('hits > 0',name='ck_auth_rate_hits'),Index('ix_auth_rate_window_start','window_start'))
    bucket: Mapped[str]=mapped_column(String(64),primary_key=True)
    window_start: Mapped[int]=mapped_column(BigInteger,primary_key=True)
    hits: Mapped[int]=mapped_column(Integer,nullable=False)
