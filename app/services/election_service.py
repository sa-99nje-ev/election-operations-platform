from typing import Optional
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.election import Election
from app.models.user import User
from app.repositories.election_repository import ElectionRepository
from app.repositories.outbox_event_repository import database_now
from app.services import election_operations as ops
from app.utils.authorization import authorize_action
from app.utils.enums import ElectionStatus
from app.utils.exceptions import ElectionNotActiveError,ElectionNotFoundError,InvalidTransitionError,ValidationError
from app.config.settings import require_api_settings


class ElectionService:
    def __init__(self,session: AsyncSession,election_repo: ElectionRepository):
        self.session=session; self.election_repo=election_repo

    @staticmethod
    def _allowed_transitions():
        return {'DRAFT':{'SCHEDULED'},'SCHEDULED':{'OPEN','DRAFT'},'OPEN':{'CLOSED'},'CLOSED':{'CERTIFIED'},'CERTIFIED':set()}

    @classmethod
    def validate_transition(cls,current,requested):
        if requested not in {item.value for item in ElectionStatus}:
            raise ValidationError('Unsupported election status')
        if requested not in cls._allowed_transitions().get(current,set()):
            raise InvalidTransitionError('Election status transition is not allowed')

    async def create_election(self,name: str,actor: User,description: Optional[str]=None,status: str='DRAFT') -> Election:
        authorize_action(actor,'election.manage')
        if not name or not name.strip(): raise ValidationError('Election name required')
        if status!='DRAFT': raise InvalidTransitionError('New elections must start in DRAFT')
        election=Election(name=name.strip(),description=description,status=status)
        await self.election_repo.create(election)
        await ops.audit(self.session,'ELECTION_CREATED',actor.id,election.id)
        await self.session.commit()
        return election

    async def get_election(self,election_id: UUID) -> Optional[Election]:
        return await self.election_repo.get_by_id(election_id)

    async def transition_status(self,election_id: UUID,new_status: str,actor: User) -> Election:
        authorize_action(actor,'election.manage')
        await ops.lifecycle_guard(self.session)
        election=await self.election_repo.get_by_id_for_update(election_id)
        if not election: raise ElectionNotFoundError('Election not found')
        self.validate_transition(election.status,new_status)
        if new_status=='CERTIFIED':
            await ops.certify(self.session,election,actor)
        else:
            now=await database_now(self.session)
            if new_status=='OPEN':
                await ops.opening_preconditions(self.session,election.id)
                election.started_at=election.started_at or now
            if new_status=='CLOSED':
                election.ended_at=election.ended_at or now
                if require_api_settings().CLOSE_BOOTHS_ON_CLOSE:
                    await ops.close_unused_booths(self.session,election.id)
            election.status=new_status
            await ops.audit(self.session,'ELECTION_'+new_status,actor.id,election.id)
        await self.session.commit()
        return election

    async def require_open_election(self,election_id: UUID) -> Election:
        election=await self.election_repo.get_by_id(election_id)
        if not election: raise ElectionNotFoundError('Election not found')
        if election.status!='OPEN': raise ElectionNotActiveError('Election is not open')
        return election
