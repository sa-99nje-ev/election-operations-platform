from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.election import Election
from app.models.user import User
from app.repositories.election_repository import ElectionRepository
from app.utils.authorization import authorize_action
from app.utils.enums import ElectionStatus
from app.utils.exceptions import ElectionNotActiveError, ValidationError


class ElectionService:
    def __init__(self, session: AsyncSession, election_repo: ElectionRepository):
        self.session = session
        self.election_repo = election_repo

    @staticmethod
    def _allowed_transitions() -> dict[str, set[str]]:
        return {
            ElectionStatus.DRAFT.value: {ElectionStatus.SCHEDULED.value},
            ElectionStatus.SCHEDULED.value: {ElectionStatus.OPEN.value, ElectionStatus.DRAFT.value},
            ElectionStatus.OPEN.value: {ElectionStatus.CLOSED.value},
            ElectionStatus.CLOSED.value: {ElectionStatus.CERTIFIED.value},
            ElectionStatus.CERTIFIED.value: set(),
        }

    async def create_election(
        self,
        name: str,
        actor: User,
        description: Optional[str] = None,
        status: str = ElectionStatus.DRAFT.value,
    ) -> Election:
        authorize_action(actor, "election.manage")
        if not name or not name.strip():
            raise ValidationError("Election name is required")
        if status != ElectionStatus.DRAFT.value:
            raise ValidationError("New elections must start in DRAFT status")
        election = Election(name=name.strip(), description=description, status=status)
        await self.election_repo.create(election)
        await self.session.commit()
        return election

    async def get_election(self, election_id: UUID) -> Optional[Election]:
        return await self.election_repo.get_by_id(election_id)

    async def transition_status(self, election_id: UUID, new_status: str, actor: User) -> Election:
        authorize_action(actor, "election.manage")
        election = await self.election_repo.get_by_id_for_update(election_id)
        if not election:
            raise ValidationError(f"Election '{election_id}' not found")
        if new_status not in {item.value for item in ElectionStatus}:
            raise ValidationError(f"Unsupported election status: {new_status}")

        allowed = self._allowed_transitions().get(election.status, set())
        if new_status not in allowed:
            raise ValidationError(f"Election status transition from {election.status} to {new_status} is not allowed")

        election.status = new_status

        if new_status == ElectionStatus.OPEN.value and election.started_at is None:
            election.started_at = datetime.now(timezone.utc)

        if new_status == ElectionStatus.CLOSED.value and election.ended_at is None:
            election.ended_at = datetime.now(timezone.utc)

        if new_status == ElectionStatus.CERTIFIED.value:
            election.ended_at = election.ended_at or datetime.now(timezone.utc)

        await self.session.commit()
        return election

    async def require_open_election(self, election_id: UUID) -> Election:
        election = await self.election_repo.get_by_id(election_id)
        if not election:
            raise ValidationError(f"Election '{election_id}' not found")
        if election.status != ElectionStatus.OPEN.value:
            raise ElectionNotActiveError(f"Election '{election.name}' is not open for voting")
        return election
