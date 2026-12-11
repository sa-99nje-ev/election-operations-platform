from sqlalchemy.ext.asyncio import AsyncSession
"""
Constituency repository for database operations on Constituency entities.

This module implements the ConstituencyRepository class that provides specialized
database operations for Constituency entities.
"""

from typing import Optional, List
from sqlalchemy import or_, select
import uuid

from app.models.constituency import Constituency
from .base import BaseRepository


class ConstituencyRepository(BaseRepository[Constituency]):
    """
    Repository for Constituency entity operations.

    Provides specialized queries and operations for Constituency entities beyond
    the generic CRUD operations from BaseRepository.
    """

    def __init__(self, session: AsyncSession):
        """
        Initialize ConstituencyRepository with Constituency model class.

        Args:
            session: SQLAlchemy database session
        """
        super().__init__(Constituency, session)


    async def get_for_update(self, constituency_id: uuid.UUID) -> Optional[Constituency]:
        stmt = (select(Constituency).where(Constituency.id == constituency_id)
                .with_for_update().execution_options(populate_existing=True))
        return (await self.session.execute(stmt)).scalars().first()
