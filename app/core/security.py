"""
Core security module for password hashing and JWT token generation.
Reads configuration dynamically from app.core.config to prevent secret leaks.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional, Any
import jwt
from functools import lru_cache
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from pwdlib.hashers.argon2 import Argon2Hasher
from pwdlib.hashers.bcrypt import BcryptHasher

from app.config.settings import require_api_settings

settings = require_api_settings()

_argon2 = Argon2Hasher()
_bcrypt = BcryptHasher()
pwd_context = PasswordHash((_argon2, _bcrypt))


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify supported Argon2id and legacy bcrypt hashes."""
    if not plain_password or not hashed_password:
        return False
    try:
        return pwd_context.verify(plain_password, hashed_password)
    except (UnknownHashError, ValueError, TypeError):
        return False


def get_password_hash(password: str) -> str:
    """Hash new local passwords using Argon2id."""
    return pwd_context.hash(password)


@lru_cache(maxsize=1)
def _dummy_hashes() -> tuple[str, str]:
    # Generated once per process, never logged or persisted.
    import secrets

    password = secrets.token_urlsafe(32)
    return _argon2.hash(password), _bcrypt.hash(password)


def verify_login_password(password: str, stored_hash: str | None) -> bool:
    """Perform work for both supported schemes for known and unknown users."""
    dummy_argon, dummy_bcrypt = _dummy_hashes()
    encoded = stored_hash or ""
    is_bcrypt = encoded.startswith(("$2a$", "$2b$", "$2y$"))
    is_argon = encoded.startswith("$argon2")
    argon_hash = encoded if is_argon else dummy_argon
    bcrypt_hash = encoded if is_bcrypt else dummy_bcrypt
    argon_result = verify_password(password, argon_hash)
    bcrypt_result = verify_password(password, bcrypt_hash)
    return bool((is_argon and argon_result) or (is_bcrypt and bcrypt_result))


def create_access_token(data: dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
    """
    Generate a signed JWT access token using configuration from settings.
    """
    to_encode = data.copy()
    to_encode.setdefault("type", "access")

    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        # Fall back to settings configured expiry (seconds -> timedelta) or default to 60 mins
        expires_seconds = settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60
        expire = datetime.now(timezone.utc) + timedelta(seconds=expires_seconds)

    to_encode.update({"exp": expire})

    # Use JWT_SECRET_KEY if defined, else fallback to SECRET_KEY from config
    signing_key = settings.JWT_SECRET_KEY
    algorithm = settings.ALGORITHM

    encoded_jwt = jwt.encode(to_encode, signing_key, algorithm=algorithm)
    return encoded_jwt


def decode_access_token(token: str) -> Optional[dict[str, Any]]:
    """
    Safely decode and validate a JWT access token.
    """
    signing_key = settings.JWT_SECRET_KEY
    algorithm = settings.ALGORITHM

    try:
        payload = jwt.decode(token, signing_key, algorithms=[algorithm], options={"require": ["exp"]})
        return payload
    except jwt.InvalidTokenError:
        return None
