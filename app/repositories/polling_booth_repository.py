from sqlalchemy.ext.asyncio import AsyncSession
"""
Polling booth repository for database operations on PollingBooth entities.

This module implements the PollingBoothRepository class that provides specialized
database operations for PollingBooth entities.
"""

from typing import Optional, List
from sqlalchemy import or_, select
import uuid

from app.models.polling_booth import PollingBooth
from .base import BaseRepository


class PollingBoothRepository(BaseRepository[PollingBooth]):
    """
    Repository for PollingBooth entity operations.

    Provides specialized queries and operations for PollingBooth entities beyond
    the generic CRUD operations from BaseRepository.
    """

    def __init__(self, session: AsyncSession):
        """
        Initialize PollingBoothRepository with PollingBooth model class.

        Args:
            session: SQLAlchemy database session
        """
        super().__init__(PollingBooth, session)

    async def get_by_id_for_update(self, booth_id: uuid.UUID) -> Optional[PollingBooth]:
        statement = select(PollingBooth).where(PollingBooth.id == booth_id).with_for_update().execution_options(populate_existing=True)
        result = await self.session.execute(statement)
        return result.scalars().first()
