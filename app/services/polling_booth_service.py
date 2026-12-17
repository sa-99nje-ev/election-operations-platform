"""
Polling booth management service handling booth code validation, capacity, and status changes.
"""
from app.services.election_operations import lifecycle_guard

import uuid
from typing import Optional, List, Dict, Any
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.polling_booth import PollingBooth
from app.models.user import User
from app.services.audit_events import append_event
from app.repositories.polling_booth_repository import PollingBoothRepository
from app.repositories.constituency_repository import ConstituencyRepository
from app.utils.enums import CONFIG, BoothStatus
from app.utils.authorization import authorize_action, authorize_role
from app.utils.exceptions import (
    DuplicateBoothError,
    ConstituencyNotFoundError,
    BoothNotFoundError,
    BoothAlreadyOpenError,
    BoothAlreadyClosedError,
    BoothCapacityExceededError,
    DatabaseError,
    ValidationError,
)


class PollingBoothService:
    """Business service for physical polling booth operations."""

    def __init__(
        self,
        session: AsyncSession,
        booth_repo: PollingBoothRepository,
        constituency_repo: ConstituencyRepository,
    ):
        self.session = session
        self.booth_repo = booth_repo
        self.constituency_repo = constituency_repo

    async def set_status_for_voting(self, booth_id: uuid.UUID, status: str, actor: User) -> PollingBooth:
        """Serialize booth status changes against vote acceptance transactions."""
        authorize_role(actor, "booth.manage")
        if status not in {BoothStatus.OPEN.value, BoothStatus.CLOSED.value}:
            raise ValidationError("Unsupported polling booth status")
        await lifecycle_guard(self.session)
        booth = await self.booth_repo.get_by_id_for_update(booth_id)
        if not booth:
            raise BoothNotFoundError(f"Booth '{booth_id}' not found")
        authorize_action(actor, "booth.manage", booth.constituency_id)
        booth.status = status
        await append_event(self.session,"BOOTH_STATUS_CHANGED",actor.id,booth.id)
        await self.session.commit()
        return booth

    async def create_booth_for_constituency(
        self,
        booth_code: str,
        location: str,
        capacity: int,
        constituency_id: uuid.UUID,
        actor: User,
    ) -> PollingBooth:
        authorize_action(actor, "booth.manage", constituency_id)
        await lifecycle_guard(self.session)
        if capacity < CONFIG.MIN_BOOTH_CAPACITY or capacity > CONFIG.MAX_BOOTH_CAPACITY:
            raise BoothCapacityExceededError(
                f"Polling booth capacity must be between {CONFIG.MIN_BOOTH_CAPACITY} and {CONFIG.MAX_BOOTH_CAPACITY}"
            )
        constituency = await self.constituency_repo.get_by_id(constituency_id)
        if constituency is None:
            raise ConstituencyNotFoundError(f"Constituency '{constituency_id}' not found")
        existing = await self.session.scalar(select(PollingBooth.id).where(PollingBooth.booth_code == booth_code))
        if existing:
            raise DuplicateBoothError(f"Polling booth code '{booth_code}' already exists")
        booth = PollingBooth(
            booth_code=booth_code,
            location=location,
            capacity=capacity,
            constituency_id=constituency_id,
            status=BoothStatus.CLOSED.value,
        )
        self.session.add(booth)
        await self.session.flush()
        await append_event(self.session,"BOOTH_CREATED",actor.id,booth.id)
        await self.session.commit()
        return booth
