"""Transactional authentication and opaque refresh families for the local synthetic demo."""
import asyncio
import hashlib
import secrets
from datetime import timedelta, timezone
from uuid import uuid4

from sqlalchemy import select, update, text, func
from app.core.security import verify_login_password, create_access_token
from app.models.user import User
from app.models.refresh_token import RefreshToken
from app.repositories.outbox_event_repository import database_now
from app.schemas.auth import TokenResponse


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def digest(value):
    return hashlib.sha256(value.encode('ascii')).hexdigest()


class AuthService:
    def __init__(self, session, user_repo, refresh_token_repo, audit_log_repo):
        self.session = session
        self.user_repo = user_repo
        self.refresh_token_repo = refresh_token_repo
        self.audit_log_repo = audit_log_repo

    async def lock_user(self, ident):
        return await self.session.scalar(select(User).where(User.id == ident).with_for_update().execution_options(populate_existing=True))

    async def audit(self, event, user_id, outcome='success'):
        await self.session.flush()
        await self.session.run_sync(lambda s: self.audit_log_repo.__class__(s).create_audit_log(event, user_id, None, outcome))

    async def issue(self, user, now, family=None, expiry=None):
        raw = secrets.token_urlsafe(32)
        token = RefreshToken(id=uuid4(), user_id=user.id, token_hash=digest(raw), family_id=family or uuid4(),
                             created_at=now, expires_at=expiry or now+timedelta(days=7), invalidated=False)
        self.session.add(token)
        await self.session.flush()
        # All access tokens from this session share the existing refresh family ID.
        access = create_access_token({'sub':str(user.id),'role':user.role,'tv':user.token_version,
                                      'sid':str(token.family_id)})
        return token, TokenResponse(access_token=access, refresh_token=raw, token_type='bearer')

    async def login(self, username, password):
        # Hash work before the user lock; recheck the exact credential and state afterwards.
        snapshot = await self.user_repo.get_by_username(username)
        stored = (snapshot.hashed_password or snapshot.password_hash) if snapshot else None
        valid = await asyncio.to_thread(verify_login_password, password, stored)
        if snapshot is None:
            # Do not append unlimited unknown-account audit rows; the request limiter handles abuse.
            return None
        user = await self.lock_user(snapshot.id)
        now = await database_now(self.session)
        if not user or not user.is_active or stored != (user.hashed_password or user.password_hash):
            return None
        if user.locked_until and utc(user.locked_until) > now:
            return None
        if not valid:
            count = 1 if user.locked_until else min(user.failed_login_count+1, 5)
            user.failed_login_count = count
            user.locked_until = now+timedelta(minutes=15) if count >= 5 else None
            await self.audit('AUTH_ACCOUNT_LOCKED' if count>=5 else 'AUTH_LOGIN_FAILED', user.id, 'failure')
            await self.session.commit()
            return None
        user.failed_login_count = 0
        user.locked_until = None
        _, result = await self.issue(user, now)
        await self.audit("AUTH_LOGIN_SUCCEEDED",user.id)
        await self.session.commit()
        return result

    async def lookup(self, raw):
        if len(raw)!=43 or not raw.isascii() or not all(c.isalnum() or c in '-_' for c in raw):
            return None, None
        key = digest(raw)
        ident = await self.session.scalar(select(RefreshToken.user_id).where(RefreshToken.token_hash==key))
        if ident is None:
            return None, None
        # All auth and administrative mutations acquire the user row before refresh rows.
        user = await self.lock_user(ident)
        row = await self.session.scalar(select(RefreshToken).where(RefreshToken.token_hash==key).with_for_update().execution_options(populate_existing=True))
        return user, row

    async def revoke(self, user_id, reason, now, family=None):
        stmt = update(RefreshToken).where(RefreshToken.user_id==user_id, RefreshToken.invalidated.is_(False))
        if family is not None:
            stmt = stmt.where(RefreshToken.family_id==family)
        result = await self.session.execute(stmt.values(invalidated=True, revoked_at=now, revoked_reason=reason).execution_options(synchronize_session=False))
        return result.rowcount

    async def refresh(self, raw):
        user, row = await self.lookup(raw)
        if user is None or row is None:
            return None
        now = await database_now(self.session)
        if utc(row.expires_at)<=now or not user.is_active:
            return None
        if row.invalidated:
            if row.replaced_by_id is not None:
                await self.revoke(user.id, 'reuse', now, row.family_id)
                await self.audit('AUTH_REFRESH_REUSE', user.id, 'failure')
                await self.session.commit()
            return None
        successor, result = await self.issue(user, now, row.family_id, utc(row.expires_at))
        row.invalidated=True
        row.last_used_at=now
        row.revoked_at=now
        row.revoked_reason='rotated'
        row.replaced_by_id=successor.id
        await self.session.commit()
        return result

    async def logout(self, raw):
        user, row = await self.lookup(raw)
        if user is not None and row is not None:
            changed = await self.revoke(user.id, 'logout', await database_now(self.session), row.family_id)
            # The existing user-row lock serializes logout and refresh. A retry
            # must not add a second successful logout audit entry.
            if changed:
                await self.audit('AUTH_LOGOUT', user.id)
            await self.session.commit()

    async def logout_all(self, actor):
        expected = actor.token_version
        user = await self.lock_user(actor.id)
        if not user or not user.is_active or user.token_version!=expected or user.token_version>=2147483647:
            return False
        user.token_version+=1
        await self.revoke(user.id, 'logout_all', await database_now(self.session))
        await self.audit('AUTH_LOGOUT_ALL', user.id)
        await self.session.commit()
        return True
