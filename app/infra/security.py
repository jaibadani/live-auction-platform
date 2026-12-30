from dataclasses import dataclass
from datetime import timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from app.infra.clock import utcnow
from app.infra.models import Role
from app.infra.settings import get_settings

_hasher = PasswordHasher()
_ISSUER = "live-auction-platform"
# Verified when the email is unknown, so both cases take the same time.
_DUMMY_HASH = _hasher.hash("no such user")


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: int
    role: Role


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    try:
        _hasher.verify(password_hash or _DUMMY_HASH, password)
    except (VerifyMismatchError, InvalidHashError):
        return False
    return password_hash is not None


def create_token(user_id: int, role: Role) -> str:
    settings, now = get_settings(), utcnow()
    claims = {
        "sub": str(user_id),
        "role": role.value,
        "iss": _ISSUER,
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_ttl_minutes),
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm="HS256")


def read_token(token: str) -> Principal | None:
    try:
        claims = jwt.decode(
            token,
            get_settings().jwt_secret,
            algorithms=["HS256"],
            issuer=_ISSUER,
            options={"require": ["exp", "sub", "role"]},
        )
        return Principal(int(claims["sub"]), Role(claims["role"]))
    except (jwt.InvalidTokenError, ValueError):
        return None
