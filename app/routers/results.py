"""Deprecated cross-election result URLs: never return merged tallies."""
from fastapi import APIRouter,Depends,HTTPException
from uuid import UUID
from app.api.deps import require_permission
router=APIRouter(prefix='/results',tags=['Results & Tallies'])


@router.get('/overall',deprecated=True)
async def get_overall_results(current_user=Depends(require_permission('results.read'))):
    raise HTTPException(410,'Use /elections/{election_id}/results',headers={'Link':'</api/elections>; rel="successor-version"'})


@router.get('/constituency/{constituency_id}',deprecated=True)
async def get_constituency_results(constituency_id: UUID,current_user=Depends(require_permission('results.read'))):
    raise HTTPException(410,'Use election-scoped results',headers={'Link':'</api/elections>; rel="successor-version"'})
