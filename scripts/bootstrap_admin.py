"""Explicit operator-only bootstrap for the local synthetic platform."""
import argparse
import getpass
import os
from pathlib import Path
import re
import stat
import sys
import uuid
import warnings

from pwdlib import PasswordHash
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session


class BootstrapError(RuntimeError):
    pass


def validate(username, password):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,49}", username):
        raise BootstrapError("Username must be 3–50 ASCII letters, digits, dots, underscores or hyphens")
    if not 16 <= len(password) <= 128 or not password.strip() or "\x00" in password:
        raise BootstrapError("Password must contain 16–128 characters and must not be blank")


def read_password():
    filename = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD_FILE")
    if filename:
        path = Path(filename)
        # Only regular, owner-readable private files; do not follow symlinks on POSIX.
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or (os.name == "posix" and (info.st_mode & 0o077)):
                raise BootstrapError("Password file must be regular and private (0600 on POSIX)")
            raw = f.read(1025)
        if len(raw) > 1024:
            raise BootstrapError("Password file too large")
        return raw.decode("utf-8").removesuffix("\n").removesuffix("\r")
    if not sys.stdin.isatty():
        raise BootstrapError("Interactive terminal or BOOTSTRAP_ADMIN_PASSWORD_FILE required")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("New API Admin password (hidden): ")
        if password != getpass.getpass("Confirm password (hidden): "):
            raise BootstrapError("Passwords do not match")
    return password


def bootstrap(raw_url, username, password, *, additional=False):
    """One transaction; only the non-elevated migration table owner can run this."""
    validate(username, password)
    url = make_url(raw_url)
    if url.drivername != "postgresql+asyncpg" or not url.username or not url.password or url.query:
        raise BootstrapError("Explicit PostgreSQL migration URL required")
    # The CLI restricts the target to the local deployment; this core also supports disposable tests.
    digest = PasswordHash.recommended().hash(password)
    if not digest.startswith("$argon2id$"):
        raise BootstrapError("Expected Argon2id password hash")
    # Reuse the existing canonical audit-chain implementation, not a parallel audit mechanism.
    import app.models  # noqa: F401
    from app.repositories.audit_log_repository import AuditLogRepository

    engine = create_engine(url.set(drivername="postgresql+psycopg"), hide_parameters=True,
                           connect_args={"connect_timeout": 5})
    try:
        with Session(engine) as session, session.begin():
            session.execute(text("SET LOCAL search_path = public, pg_catalog"))
            session.execute(text("SET LOCAL lock_timeout = '15s'"))
            identity = session.execute(text("""
                SELECT current_database(), current_user,
                       NOT (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication OR r.rolbypassrls),
                       (SELECT count(*) = 3 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                        WHERE n.nspname='public' AND c.relname IN ('users','audit_logs','audit_chain_state')
                        AND c.relowner=r.oid)
                FROM pg_roles r WHERE r.rolname=current_user
            """)).one()
            if tuple(identity) != (url.database, url.username, True, True):
                raise BootstrapError("Refusing non-migrator or elevated database identity")
            if session.scalar(text("SELECT version_num FROM public.alembic_version")) not in ("d4e07f6a8b32", "e5f08a7b9c43", "f6a07b8c9d54", "a7b04d9c8e65", "b8c05e9d1f72", "c9d06f1e2a83", "d0e09a2f3b94", "e1f10b3c4d85"):
                raise BootstrapError("Expected supported identity schema; review bootstrap compatibility")
            # This conflicts with INSERT, UPDATE and other bootstraps, even for different usernames.
            session.execute(text("LOCK TABLE public.users IN SHARE ROW EXCLUSIVE MODE"))
            if not additional and session.scalar(text("SELECT EXISTS (SELECT 1 FROM public.users WHERE role='Admin')")):
                raise BootstrapError("An Admin already exists; default bootstrap refused")
            if session.scalar(text("SELECT EXISTS (SELECT 1 FROM public.users WHERE lower(username)=lower(:name))"), {"name": username}):
                raise BootstrapError("Username already exists")
            user_id = uuid.uuid4()
            session.execute(text("""
                INSERT INTO public.users (id, username, role, is_active, hashed_password, password_hash)
                VALUES (:id, :name, 'Admin', true, :digest, :digest)
            """), {"id": user_id, "name": username, "digest": digest})
            # M04 initializes the singleton. Fail closed rather than recreate a missing checkpoint.
            if session.scalar(text("SELECT id FROM public.audit_chain_state WHERE id=1 FOR UPDATE")) != 1:
                raise BootstrapError("Audit chain state missing")
            AuditLogRepository(session).create_audit_log("ADMIN_BOOTSTRAPPED", None, user_id, "success")
        return user_id
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", required=True)
    parser.add_argument("--additional", action="store_true", help="Explicitly permit an additional Admin")
    args = parser.parse_args()
    try:
        raw = os.environ.get("MIGRATION_DATABASE_URL", "")
        url = make_url(raw)
        if url.host != "postgres" or url.database != "election_db" or url.port not in (None, 5432):
            raise BootstrapError("Run from the local Compose migration container")
        if args.additional and input("Type ADDITIONAL to confirm another Admin: ") != "ADDITIONAL":
            raise BootstrapError("Cancelled")
        print(bootstrap(raw, args.username, read_password(), additional=args.additional))
    except BootstrapError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        raise SystemExit("Bootstrap failed: " + type(exc).__name__) from None


if __name__ == "__main__":
    main()
