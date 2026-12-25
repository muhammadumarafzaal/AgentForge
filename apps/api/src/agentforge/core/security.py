import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from agentforge.core.config import get_settings

_hasher = PasswordHasher()
_ALGORITHM = "HS256"
_RESET_AUDIENCE = "password-reset"
RESET_TTL = timedelta(minutes=30)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


@lru_cache
def _dummy_hash() -> str:
    return _hasher.hash(secrets.token_urlsafe(16))


def verify_password(password: str, password_hash: str | None) -> bool:
    """Check a password. An unknown user costs the same time as a wrong password."""
    try:
        _hasher.verify(password_hash or _dummy_hash(), password)
    except (VerificationError, InvalidHashError):
        return False
    return password_hash is not None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Hash a high-entropy random token. Not suitable for passwords."""
    return hashlib.sha256(token.encode()).hexdigest()


def tokens_match(token: str, token_hash: str) -> bool:
    return hmac.compare_digest(hash_token(token), token_hash)


def create_access_token(user_id: UUID, session_id: UUID) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    claims = {
        "sub": str(user_id),
        "sid": str(session_id),
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_minutes),
    }
    return jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm=_ALGORITHM)


def decode_access_token(token: str) -> tuple[UUID, UUID] | None:
    """Return (user_id, session_id), or None when the token is invalid or expired."""
    try:
        claims = jwt.decode(
            token,
            get_settings().jwt_secret.get_secret_value(),
            algorithms=[_ALGORITHM],
            options={"require": ["sub", "sid", "exp"]},
        )
        return UUID(claims["sub"]), UUID(claims["sid"])
    except (jwt.InvalidTokenError, ValueError):
        return None


def _fingerprint(password_hash: str) -> str:
    return hashlib.sha256(password_hash.encode()).hexdigest()[:32]


def create_reset_token(user_id: UUID, password_hash: str) -> str:
    """A link that works once: using it changes the password hash it is tied to."""
    claims = {
        "sub": str(user_id),
        "aud": _RESET_AUDIENCE,
        "pwd": _fingerprint(password_hash),
        "exp": datetime.now(UTC) + RESET_TTL,
    }
    return jwt.encode(claims, get_settings().jwt_secret.get_secret_value(), algorithm=_ALGORITHM)


def read_reset_token(token: str) -> tuple[UUID, str] | None:
    """Return (user_id, password fingerprint), or None when the token is invalid or expired."""
    try:
        claims = jwt.decode(
            token,
            get_settings().jwt_secret.get_secret_value(),
            algorithms=[_ALGORITHM],
            audience=_RESET_AUDIENCE,
            options={"require": ["sub", "aud", "pwd", "exp"]},
        )
        return UUID(claims["sub"]), str(claims["pwd"])
    except (jwt.InvalidTokenError, ValueError):
        return None


def matches_fingerprint(password_hash: str, fingerprint: str) -> bool:
    return hmac.compare_digest(_fingerprint(password_hash), fingerprint)


@lru_cache
def _fernet() -> MultiFernet:
    """Encrypts with the first key and decrypts with any of them, so keys can be rotated."""
    keys = get_settings().credential_encryption_key.get_secret_value().split(",")
    return MultiFernet([Fernet(key) for key in keys])


def seal(data: bytes) -> bytes:
    """Encrypt and authenticate data that only this application may write or read."""
    return _fernet().encrypt(data)


def unseal(data: bytes) -> bytes:
    try:
        return _fernet().decrypt(data)
    except InvalidToken:
        raise RuntimeError("Stored data was changed or uses another encryption key") from None


def encrypt_secret(value: str) -> bytes:
    return _fernet().encrypt(value.encode())


def rotate_secret(value: bytes) -> bytes:
    return _fernet().rotate(value)


def decrypt_secret(value: bytes) -> str:
    try:
        return _fernet().decrypt(value).decode()
    except InvalidToken:
        raise RuntimeError("Stored credential cannot be decrypted with the current key") from None
