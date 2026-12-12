"""Bounded, filter-bound keyset pagination; no national identifier in voter lists."""
import base64
import hashlib
import hmac
import json
from datetime import datetime
from uuid import UUID
from fastapi import HTTPException
from sqlalchemy import select, and_, or_
from app.config.settings import require_api_settings


def scope_for(actor,requested,*,voter_self=False):
    if actor.role.upper()=='POLLING_OFFICER':
        if actor.constituency_id is None or requested is not None and requested!=actor.constituency_id:
            raise HTTPException(403,'Scope denied')
        return actor.constituency_id
    return requested


def _signature(payload):
    return hmac.new(require_api_settings().JWT_SECRET_KEY.encode(),b'eop-list-v1:'+payload,hashlib.sha256).digest()


def _encode(row,scope):
    payload=json.dumps([row.created_at.isoformat(),str(row.id),scope],separators=(',',':')).encode()
    return base64.urlsafe_b64encode(payload+_signature(payload)).decode().rstrip('=')


def _decode(value,scope):
    try:
        if len(value)>2048:
            raise ValueError()
        raw=base64.b64decode(value+'='*((-len(value))%4),altchars=b'-_',validate=True)
        payload,signature=raw[:-32],raw[-32:]
        if not hmac.compare_digest(signature,_signature(payload)):
            raise ValueError()
        stamp,ident,bound=json.loads(payload)
        if bound!=scope:
            raise ValueError()
        return datetime.fromisoformat(stamp),UUID(ident)
    except (ValueError,TypeError,UnicodeError):
        raise HTTPException(422,'Invalid cursor') from None


async def page(db,model,actor,limit,cursor,scope=None,status=None,self_only=False,serialize=None):
    filters=[]
    if scope is not None:
        filters.append(model.constituency_id==scope)
    if status is not None:
        filters.append(model.status==status)
    if self_only:
        filters.append(model.user_id==actor.id)
    binding=[model.__tablename__,str(actor.id),str(scope),status,self_only]
    stmt=select(model).where(*filters).order_by(model.created_at,model.id).limit(limit+1)
    if cursor:
        stamp,ident=_decode(cursor,binding)
        stmt=stmt.where(or_(model.created_at>stamp,and_(model.created_at==stamp,model.id>ident)))
    rows=list((await db.scalars(stmt)).all())
    items=[serialize(r) for r in rows[:limit]]
    return {'items':items,'next_cursor':_encode(rows[limit-1],binding) if len(rows)>limit else None}
