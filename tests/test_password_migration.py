import bcrypt
import pytest

from app.core.security import get_password_hash, verify_password


def test_new_argon2_hash_and_legacy_bcrypt_verification():
    password = "synthetic-only-password"
    modern = get_password_hash(password)
    legacy = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    assert modern.startswith("$argon2id$")
    assert verify_password(password, modern)
    assert verify_password(password, legacy)
    assert not verify_password("incorrect", modern)
    assert not verify_password("incorrect", legacy)
    assert not verify_password(password, "unsupported-hash")


@pytest.mark.asyncio
async def test_login_rejects_unknown_and_invalid_accounts_without_linking():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.database import Base
    import app.models  # noqa: F401
    from app.models.user import User
    from app.services.factories import ServiceFactory
    password = 'synthetic-only-password'
    legacy = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            account=User(username='present',role='Voter',is_active=True,hashed_password=legacy)
            session.add(account)
            await session.commit()
            service=ServiceFactory.get_auth_service(session)
            assert await service.login('missing',password) is None
            assert await service.login('present','incorrect') is None
            assert (await service.login('present',password)).access_token
            assert account.hashed_password==legacy
    finally:
        await engine.dispose()


def test_access_token_requires_expiry_and_valid_signature():
    import jwt

    from app.config.settings import settings
    from app.core.security import create_access_token, decode_access_token

    valid = create_access_token({"sub": "synthetic-id"})
    missing_exp = jwt.encode({"sub": "synthetic-id"}, settings.JWT_SECRET_KEY, algorithm=settings.ALGORITHM)
    wrong_key = jwt.encode(
        {"sub": "synthetic-id", "exp": 4102444800},
        "unrelated-test-key-with-at-least-32-bytes",
        algorithm=settings.ALGORITHM,
    )
    assert decode_access_token(valid)["sub"] == "synthetic-id"
    assert decode_access_token(missing_exp) is None
    assert decode_access_token(wrong_key) is None
