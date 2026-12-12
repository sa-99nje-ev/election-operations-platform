"""Rotate an existing legacy admin account via the restricted migration runtime.
No account creation, no role password changes, no password logging.
"""
import asyncio
import getpass
import os

from pwdlib import PasswordHash
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine


async def rotate():
    raw = os.environ.get('MIGRATION_DATABASE_URL', '')
    url = make_url(raw)
    if url.database != 'election_db' or url.host != 'postgres' or url.drivername != 'postgresql+asyncpg':
        raise SystemExit('Run only in the local Compose migration service against election_db.')
    if input('Type ROTATE to replace the existing admin_user password: ') != 'ROTATE':
        raise SystemExit('Cancelled; no changes made.')
    secret = getpass.getpass('New admin password (at least 20 characters): ')
    confirmation = getpass.getpass('Repeat new password: ')
    if secret != confirmation or len(secret) < 20 or len(secret) > 128:
        raise SystemExit('Passwords must match and contain 20–128 characters.')
    digest = await asyncio.to_thread(PasswordHash.recommended().hash, secret)
    engine = create_async_engine(url, hide_parameters=True)
    try:
        async with engine.begin() as conn:
            identity = (await conn.execute(text("SELECT current_database(), current_user, rolsuper FROM pg_roles WHERE rolname=current_user"))).one()
            if identity[0] != 'election_db' or identity[1] != url.username or identity[2]:
                raise RuntimeError('Unexpected database or elevated identity')
            row = (await conn.execute(text("SELECT id, role FROM public.users WHERE username=:name FOR UPDATE"), {'name': 'admin_user'})).one_or_none()
            if row is None:
                print('Legacy admin account absent. No changes made.')
                return
            if row.role.upper() != 'ADMIN':
                raise RuntimeError('Existing admin_user is not an administrator; review manually.')
            await conn.execute(text('UPDATE public.users SET hashed_password=:digest, password_hash=:digest, token_version=token_version+1, password_changed_at=clock_timestamp() WHERE id=:id'), {'digest': digest, 'id': row.id})
            await conn.execute(text('UPDATE public.refresh_tokens SET invalidated=true, revoked_at=clock_timestamp(), revoked_reason=\'operator_rotation\' WHERE user_id=:id'), {'id': row.id})
        print('Legacy administrator password rotated; previous access JWTs invalidated by token version.')
    finally:
        await engine.dispose()


if __name__ == '__main__':
    asyncio.run(rotate())
