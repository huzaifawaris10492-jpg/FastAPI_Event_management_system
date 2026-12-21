"""Password hashing, JWT access tokens and one-time reset tokens."""

import asyncio
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import bcrypt
import jwt

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.exceptions import Unauthorized

MAX_PASSWORD_BYTES = 72  # bcrypt ignores/rejects anything longer
_dummy_hash: str | None = None


def hash_password(password: str) -> str:
    rounds = get_settings().bcrypt_rounds
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except ValueError:
        return False


async def ahash_password(password: str) -> str:
    """bcrypt is CPU-bound: keep it off the event loop."""
    return await asyncio.to_thread(hash_password, password)


async def averify_password(password: str, password_hash: str) -> bool:
    return await asyncio.to_thread(verify_password, password, password_hash)


async def burn_password_check(password: str) -> None:
    """Spend the same time as a real check so unknown emails are not distinguishable by latency."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = await ahash_password(secrets.token_urlsafe(8))
    await averify_password(password, _dummy_hash)


@dataclass(frozen=True)
class IssuedToken:
    token: str
    jti: str
    expires_at: datetime


@dataclass(frozen=True)
class TokenPayload:
    user_id: int
    jti: str
    token_version: int
    expires_at: datetime


def create_access_token(user_id: int, token_version: int) -> IssuedToken:
    settings = get_settings()
    issued = utcnow()
    expires_at = issued + timedelta(minutes=settings.access_token_expire_minutes)
    jti = uuid.uuid4().hex
    claims = {
        "sub": str(user_id),
        "jti": jti,
        "tv": token_version,
        "iat": int(issued.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return IssuedToken(token=token, jti=jti, expires_at=expires_at)


def decode_access_token(token: str) -> TokenPayload:
    settings = get_settings()
    try:
        # Expiry is checked below against the application clock (so it can be frozen in tests).
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"verify_exp": False, "verify_iat": False, "require": ["sub", "jti", "tv", "exp"]},
        )
        user_id = int(claims["sub"])
        expires_at = datetime.fromtimestamp(int(claims["exp"]), tz=utcnow().tzinfo)
        token_version = int(claims["tv"])
        jti = str(claims["jti"])
    except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
        raise Unauthorized("Invalid authentication token.", code="invalid_token") from exc
    if utcnow() >= expires_at:
        raise Unauthorized("Authentication token has expired.", code="token_expired")
    return TokenPayload(user_id=user_id, jti=jti, token_version=token_version, expires_at=expires_at)


def new_reset_token() -> tuple[str, str]:
    """Return (raw token to email, sha256 digest to store). Only the digest is persisted."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_reset_token(raw)


def hash_reset_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
