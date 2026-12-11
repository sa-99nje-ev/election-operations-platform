from typing import Optional, Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.election import Election
from app.repositories.base import BaseRepository


class ElectionRepository(BaseRepository[Election]):
    def __init__(self, session: AsyncSession):
        super().__init__(Election, session)

    async def get_by_id_for_update(self, election_id: UUID) -> Optional[Election]:
        statement = select(Election).where(Election.id == election_id).with_for_update().execution_options(populate_existing=True)
        result = await self.session.execute(statement)
        return result.scalars().first()

    async def get_by_id_for_voting(self, election_id: UUID) -> Optional[Election]:
        statement = select(Election).where(Election.id == election_id).with_for_update(read=True).execution_options(populate_existing=True)
        result = await self.session.execute(statement)
        return result.scalars().first()

    async def get_by_name(self, name: str) -> Optional[Election]:
        stmt = select(Election).where(Election.name == name)
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def list_active(self) -> Sequence[Election]:
        stmt = select(Election).where(Election.status == "OPEN").order_by(Election.started_at)
        result = await self.session.execute(stmt)
        return result.scalars().all()
