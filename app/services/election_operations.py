"""Election-scoped operations for the local synthetic demonstration."""
import hashlib
import json
from fastapi import HTTPException
from sqlalchemy import and_, exists, func, select, text, update
from app.models.election import Election
from app.models.election_candidate import ElectionCandidate as EC
from app.models.candidate import Candidate
from app.models.polling_booth import PollingBooth
from app.models.voting_record import VotingRecord
from app.models.result_snapshot import ResultSnapshot
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.outbox_event_repository import database_now
from app.utils.authorization import authorize_action
from app.utils.enums import CONFIG
from app.utils.exceptions import ElectionNotFoundError, InvalidTransitionError, CandidateNotFoundError, MaxCandidatesReachedError


async def lifecycle_guard(db):
    # Shared booths have no election_id; serialize administrative topology changes.
    if db.get_bind().dialect.name == 'postgresql':
        await db.execute(text("SET LOCAL lock_timeout = '5s'"))
        await db.execute(text('SELECT pg_advisory_xact_lock(657230514)'))


async def audit(db,event,actor,target,details=None):
    await db.flush()
    return await db.run_sync(lambda s: AuditLogRepository(s).create_audit_log(event,actor,target,'success',details=details))


async def lock_election(db, ident):
    election=await db.scalar(select(Election).where(Election.id==ident).with_for_update().execution_options(populate_existing=True))
    if election is None:
        raise ElectionNotFoundError('Election not found')
    return election


async def register(db,election_id,candidate_id,actor):
    authorize_action(actor,'candidate.register')
    election=await lock_election(db,election_id)
    if election.status not in ('DRAFT','SCHEDULED'):
        raise InvalidTransitionError('Registration is closed')
    candidate=await db.get(Candidate,candidate_id)
    if candidate is None:
        raise CandidateNotFoundError('Candidate not found')
    if await db.get(EC,(election_id,candidate_id)) is not None:
        raise HTTPException(409,'Candidacy already recorded')
    count=await db.scalar(select(func.count()).select_from(EC).where(EC.election_id==election_id,EC.constituency_id==candidate.constituency_id,EC.status=='REGISTERED'))
    if count>=CONFIG.MAX_CANDIDATES_PER_CONSTITUENCY:
        raise MaxCandidatesReachedError('Election constituency candidate limit')
    row=EC(election_id=election_id,candidate_id=candidate_id,constituency_id=candidate.constituency_id,registered_by=actor.id,status='REGISTERED')
    db.add(row)
    await audit(db,'CANDIDACY_REGISTERED',actor.id,candidate_id)
    await db.commit()
    return {'election_id':str(election_id),'candidate_id':str(candidate_id),'status':'REGISTERED'}


async def withdraw(db,election_id,candidate_id,actor):
    authorize_action(actor,'candidate.register')
    election=await lock_election(db,election_id)
    if election.status not in ('DRAFT','SCHEDULED'):
        raise InvalidTransitionError('Withdrawal is closed')
    row=await db.get(EC,(election_id,candidate_id))
    if row is None:
        raise CandidateNotFoundError('Candidacy not found')
    if row.status!='REGISTERED':
        raise InvalidTransitionError('Candidacy already withdrawn')
    row.status='WITHDRAWN'
    row.withdrawn_at=await database_now(db)
    await audit(db,'CANDIDACY_WITHDRAWN',actor.id,candidate_id)
    await db.commit()
    return {'election_id':str(election_id),'candidate_id':str(candidate_id),'status':'WITHDRAWN'}


async def opening_preconditions(db,election_id):
    open_scopes=set((await db.scalars(select(PollingBooth.constituency_id).where(PollingBooth.status=='OPEN').distinct())).all())
    registered=set((await db.scalars(select(EC.constituency_id).where(EC.election_id==election_id,EC.status=='REGISTERED').distinct())).all())
    if not open_scopes or not open_scopes <= registered:
        raise InvalidTransitionError('Opening preconditions not satisfied')


async def close_unused_booths(db,election_id):
    # Keep a shared booth open if another OPEN election uses its constituency.
    affected=select(EC.constituency_id).where(EC.election_id==election_id,EC.status=='REGISTERED')
    other=select(EC.constituency_id).join(Election,EC.election_id==Election.id).where(Election.id!=election_id,Election.status=='OPEN',EC.status=='REGISTERED')
    await db.execute(update(PollingBooth).where(PollingBooth.status=='OPEN',PollingBooth.constituency_id.in_(affected),PollingBooth.constituency_id.not_in(other)).values(status='CLOSED'))


def canonical(obj):
    return json.dumps(obj,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


async def compute(db,election_id,constituency_id=None):
    stmt=(select(EC.candidate_id,EC.constituency_id,Candidate.full_name,Candidate.party,func.count(VotingRecord.id).label('votes'))
        .select_from(EC).join(Candidate,Candidate.id==EC.candidate_id)
        .outerjoin(VotingRecord,and_(VotingRecord.election_id==EC.election_id,VotingRecord.candidate_id==EC.candidate_id,VotingRecord.status=='COMMITTED'))
        .where(EC.election_id==election_id,EC.status=='REGISTERED')
        .group_by(EC.candidate_id,EC.constituency_id,Candidate.full_name,Candidate.party).order_by(EC.candidate_id))
    if constituency_id is not None:
        stmt=stmt.where(EC.constituency_id==constituency_id)
    rows=(await db.execute(stmt)).all()
    items=[{'candidate_id':str(r.candidate_id),'constituency_id':str(r.constituency_id),'candidate_name':r.full_name,'party':r.party,'votes':int(r.votes)} for r in rows]
    return {'election_id':str(election_id),'total_votes':sum(r['votes'] for r in items),'candidates':items}


async def certify(db,election,actor):
    if election.status!='CLOSED':
        raise InvalidTransitionError('Only closed elections may be certified')
    results=await compute(db,election.id)
    blob=canonical(results)
    digest=hashlib.sha256(blob.encode('utf-8')).hexdigest()
    now=await database_now(db)
    entry=await audit(db,'ELECTION_CERTIFIED',actor.id,election.id,{'snapshot_sha256':digest,'total_votes':results['total_votes']})
    db.add(ResultSnapshot(election_id=election.id,snapshot_json=blob,snapshot_sha256=digest,total_votes=results['total_votes'],created_by=actor.id,created_at=now,audit_sequence=entry.sequence_number))
    election.status='CERTIFIED'
    election.certified_at=now
    election.certified_by=actor.id
    election.ended_at=election.ended_at or now
    await db.flush()


async def snapshot(db,election_id):
    row=await db.scalar(select(ResultSnapshot).join(Election,Election.id==ResultSnapshot.election_id).where(ResultSnapshot.election_id==election_id,Election.status=='CERTIFIED'))
    if row is None:
        raise HTTPException(404,'Final snapshot not found')
    if hashlib.sha256(row.snapshot_json.encode('utf-8')).hexdigest()!=row.snapshot_sha256:
        raise RuntimeError('Snapshot digest mismatch')
    results=json.loads(row.snapshot_json)
    return {'election_id':str(row.election_id),'snapshot_sha256':row.snapshot_sha256,'created_at':row.created_at,'created_by':str(row.created_by),'audit_sequence':row.audit_sequence,'results':results,'trust_model':'synthetic-demonstration'}


async def read_results(db,election_id,actor,constituency_id=None):
    # Use one election row SHARE lock to keep lifecycle state stable across the result query.
    # API has UPDATE on elections; ballot writers also SHARE, so provisional totals remain a
    # single-statement MVCC snapshot without blocking vote acceptance unnecessarily.
    election=await db.scalar(select(Election).where(Election.id==election_id).with_for_update(read=True))
    if election is None:
        raise ElectionNotFoundError('Election not found')
    if election.status=='CERTIFIED':
        result=await snapshot(db,election_id)
        if constituency_id is not None:
            items=[r for r in result['results']['candidates'] if r['constituency_id']==str(constituency_id)]
            return {'election_id':str(election_id),'status':'final','source_snapshot_sha256':result['snapshot_sha256'],'constituency_id':str(constituency_id),'total_votes':sum(r['votes'] for r in items),'candidates':items,'trust_model':'synthetic-demonstration'}
        return {'status':'final',**result}
    if actor.role.upper() not in {'ADMIN','ELECTION_OFFICER'}:
        raise HTTPException(403,'Provisional results restricted')
    return {'status':'provisional','trust_model':'synthetic-demonstration',**await compute(db,election_id,constituency_id)}
